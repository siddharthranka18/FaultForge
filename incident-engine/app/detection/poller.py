import asyncio
from collections import OrderedDict
import logging
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List, Set
import httpx

from app.config import (
    PROMETHEUS_URL,
    PROMETHEUS_POLL_INTERVAL_SECONDS,
    ENABLE_PROMETHEUS_POLLING,
    PROMETHEUS_REQUEST_TIMEOUT_SECONDS,
)
from app.db.repository import (
    is_alert_episode_ingested,
    get_all_ingested_episode_ids,
    get_active_incident_by_service_alert,
    get_open_prometheus_incidents,
)
from app.detection.detector import normalize_prometheus_alert
from app.incident.manager import handle_firing_alert, resolve_incident_by_id

logger = logging.getLogger("faultforge.incident_engine.poller")


class PrometheusAlertPoller:
    """
    Background poller that periodically retrieves active alerts from Prometheus
    and processes them through the FaultForge Incident Engine.
    """

    def __init__(
        self,
        prometheus_url: Optional[str] = None,
        poll_interval: Optional[int] = None,
        enabled: Optional[bool] = None,
        timeout: Optional[float] = None,
    ):
        self.prometheus_url = (prometheus_url or PROMETHEUS_URL).rstrip("/")
        self.poll_interval = poll_interval if poll_interval is not None else PROMETHEUS_POLL_INTERVAL_SECONDS
        self.enabled = enabled if enabled is not None else ENABLE_PROMETHEUS_POLLING
        self.timeout = timeout if timeout is not None else PROMETHEUS_REQUEST_TIMEOUT_SECONDS

        self._task: Optional[asyncio.Task] = None
        self._running: bool = False
        self._lock = asyncio.Lock()

        self.last_poll_time: Optional[datetime] = None
        self.last_success_time: Optional[datetime] = None
        self.last_error: Optional[str] = None

        self.alerts_fetched_last_cycle: int = 0
        self.alerts_ingested_last_cycle: int = 0
        self.alerts_resolved_last_cycle: int = 0
        self.total_polls: int = 0
        self.total_alerts_ingested: int = 0
        self.total_alerts_resolved: int = 0

        self._seen_episodes: "OrderedDict[str, None]" = OrderedDict()
        self._max_seen_episodes: int = 10_000
        self._tracked_firing_alerts: Dict[str, Dict[str, Any]] = {}
        self._restore_open_incidents = False

    def _remember_episode(self, episode_id: str) -> None:
        if not episode_id:
            return
        self._seen_episodes[episode_id] = None
        self._seen_episodes.move_to_end(episode_id)
        while len(self._seen_episodes) > self._max_seen_episodes:
            self._seen_episodes.popitem(last=False)

    @staticmethod
    def compute_alert_identity(labels: Dict[str, Any]) -> str:
        """
        Compute a stable alert identity based on relevant labels (alertname, service, instance).
        Preserves the service + alert_name relationship and excludes dynamic fields like timestamps.
        """
        alert_name = labels.get("alertname") or labels.get("alert_name") or ""
        service = labels.get("service") or ""
        instance = labels.get("instance") or ""
        return f"alertname={alert_name}|service={service}|instance={instance}"

    @staticmethod
    def compute_episode_id(alert: Dict[str, Any]) -> str:
        """
        Compute a stable, deterministic episode ID for an alert to prevent
        repeated occurrences from being created during ongoing firing periods.
        """
        fingerprint = alert.get("fingerprint")
        labels = alert.get("labels", {})
        active_at = alert.get("activeAt", "")

        labels_key = ",".join(f"{k}={labels[k]}" for k in sorted(labels.keys()))
        if fingerprint:
            return f"{fingerprint}@{active_at}"
        return f"{labels_key}@{active_at}"

    def load_persisted_episodes(self) -> None:
        """Load already ingested episode IDs from PostgreSQL to survive process restarts."""
        try:
            persisted = get_all_ingested_episode_ids()
            for ep in persisted:
                self._remember_episode(ep)
            logger.info("Loaded %d ingested alert episodes from database.", len(persisted))
        except Exception as exc:
            logger.warning("Failed to load persisted alert episodes from database: %s", exc)

    def start(self) -> None:
        """Start the background polling task if enabled and not already running."""
        if not self.enabled:
            logger.info("Prometheus alert polling is disabled (ENABLE_PROMETHEUS_POLLING=false).")
            return

        if self._running:
            logger.warning("Prometheus alert poller is already running in this process.")
            return

        self.load_persisted_episodes()
        self._restore_open_incidents = True
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info(
            "Prometheus alert poller started. Target: %s/api/v1/alerts (Interval: %ds)",
            self.prometheus_url,
            self.poll_interval,
        )

    async def stop(self) -> None:
        """Stop the background polling task gracefully."""
        if not self._running:
            return

        logger.info("Stopping Prometheus alert poller...")
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        logger.info("Prometheus alert poller stopped cleanly.")

    async def _fetch_alerts(self) -> List[Dict[str, Any]]:
        """Fetch active alerts from Prometheus API."""
        endpoint = f"{self.prometheus_url}/api/v1/alerts"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.get(endpoint)
            resp.raise_for_status()
            body = resp.json()
            if body.get("status") != "success":
                raise ValueError(f"Prometheus API response status: {body.get('status')}")
            data = body.get("data")
            alerts = data.get("alerts") if isinstance(data, dict) else None
            if not isinstance(alerts, list) or any(
                not isinstance(alert, dict)
                or alert.get("state") not in ("firing", "pending", "inactive")
                or not isinstance(alert.get("labels"), dict)
                or not (alert["labels"].get("alertname") or alert["labels"].get("alert_name"))
                for alert in alerts
            ):
                raise ValueError("Prometheus returned an invalid alert snapshot")
            return alerts

    async def poll_cycle(self) -> Dict[str, Any]:
        """
        Execute a single polling cycle:
        1. Fetch active alerts from Prometheus.
        2. Identify currently firing alerts and their stable alert identities.
        3. Ingest new firing alerts or correlate existing episodes into the Incident Engine.
        4. Track active firing alerts across cycles.
        5. Synchronize resolution: detect previously tracked firing alerts that are no longer active/firing.
        6. Automatically resolve corresponding OPEN incidents using existing resolution logic.
        """
        async with self._lock:
            self.total_polls += 1
            now = datetime.now(timezone.utc)
            self.last_poll_time = now
            self.alerts_fetched_last_cycle = 0
            self.alerts_ingested_last_cycle = 0
            self.alerts_resolved_last_cycle = 0

            try:
                alerts = await self._fetch_alerts()
                self.alerts_fetched_last_cycle = len(alerts)

                current_firing_identities: Set[str] = set()
                current_firing_service_alert: Set[tuple] = set()

                for alert in alerts:
                    state = str(alert.get("state", "")).lower()
                    # Only process firing alerts; ignore pending or inactive
                    if state != "firing":
                        continue

                    labels = alert.get("labels", {})
                    identity = self.compute_alert_identity(labels)
                    current_firing_identities.add(identity)

                    alert_name = labels.get("alertname") or labels.get("alert_name", "")
                    service = labels.get("service", "")
                    instance = labels.get("instance")
                    if service and alert_name:
                        current_firing_service_alert.add((service, alert_name))

                    episode_id = self.compute_episode_id(alert)
                    incident_id: Optional[str] = None

                    # Deduplication check: in-memory or persisted in DB
                    if episode_id in self._seen_episodes:
                        tracked = self._tracked_firing_alerts.get(identity)
                        if tracked and tracked.get("incident_id"):
                            incident_id = tracked["incident_id"]
                        else:
                            active_inc = get_active_incident_by_service_alert(service, alert_name)
                            if active_inc:
                                incident_id = active_inc["incident_id"]
                    elif is_alert_episode_ingested(episode_id):
                        self._remember_episode(episode_id)
                        tracked = self._tracked_firing_alerts.get(identity)
                        if tracked and tracked.get("incident_id"):
                            incident_id = tracked["incident_id"]
                        else:
                            active_inc = get_active_incident_by_service_alert(service, alert_name)
                            if active_inc:
                                incident_id = active_inc["incident_id"]
                    else:
                        # Normalize into AlertSignal
                        signal = normalize_prometheus_alert(alert, episode_id=episode_id)
                        if not signal.alert_name or not signal.service:
                            continue

                        # Ingest via existing incident manager
                        outcome = handle_firing_alert(signal)
                        incident_id = outcome.get("incident_id")

                        self._remember_episode(episode_id)
                        self.alerts_ingested_last_cycle += 1
                        self.total_alerts_ingested += 1

                    # Track this alert as currently firing
                    self._tracked_firing_alerts[identity] = {
                        "identity": identity,
                        "service": service,
                        "alert_name": alert_name,
                        "instance": instance,
                        "incident_id": incident_id,
                        "labels": dict(labels),
                    }

                # A restart can miss the entire transition from firing to clear.
                # Restore links only after a complete, successful Prometheus read.
                if self._restore_open_incidents:
                    for incident in get_open_prometheus_incidents():
                        identity = f"persisted:{incident['incident_id']}"
                        self._tracked_firing_alerts[identity] = incident
                    self._restore_open_incidents = False

                # Resolution synchronization:
                # Find previously tracked firing alerts that are no longer active/firing in Prometheus
                disappeared_identities = set(self._tracked_firing_alerts.keys()) - current_firing_identities
                for disappeared_id in disappeared_identities:
                    tracked = self._tracked_firing_alerts[disappeared_id]
                    service = tracked["service"]
                    alert_name = tracked["alert_name"]

                    # If this (service, alert_name) is still firing on another instance/identity, do not resolve yet
                    if (service, alert_name) in current_firing_service_alert:
                        self._tracked_firing_alerts.pop(disappeared_id)
                        continue

                    target_incident_id = tracked.get("incident_id")
                    if not target_incident_id:
                        active_inc = get_active_incident_by_service_alert(service, alert_name)
                        if active_inc:
                            target_incident_id = active_inc["incident_id"]

                    if target_incident_id:
                        res = resolve_incident_by_id(target_incident_id)
                        if res and res.get("action") == "RESOLVED":
                            self.alerts_resolved_last_cycle += 1
                            self.total_alerts_resolved += 1
                            logger.info(
                                "Prometheus poller: alert '%s' on '%s' cleared. Auto-resolved incident %s.",
                                alert_name,
                                service,
                                target_incident_id,
                            )
                        elif res and res.get("action") == "ALREADY_RESOLVED":
                            logger.info(
                                "Prometheus poller: alert '%s' on '%s' cleared. Incident %s was already resolved.",
                                alert_name,
                                service,
                                target_incident_id,
                            )
                    self._tracked_firing_alerts.pop(disappeared_id)

                self.last_success_time = datetime.now(timezone.utc)
                self.last_error = None

                logger.debug(
                    "Poll cycle complete. Fetched: %d, Ingested: %d, Resolved: %d",
                    self.alerts_fetched_last_cycle,
                    self.alerts_ingested_last_cycle,
                    self.alerts_resolved_last_cycle,
                )

            except Exception as exc:
                self.last_error = str(exc)
                logger.warning("Prometheus alert poll failed: %s", exc)

            return {
                "fetched": self.alerts_fetched_last_cycle,
                "ingested": self.alerts_ingested_last_cycle,
                "resolved": self.alerts_resolved_last_cycle,
                "error": self.last_error,
            }

    async def _run_loop(self) -> None:
        """Internal background loop running poll_cycle at the configured interval."""
        while self._running:
            try:
                await self.poll_cycle()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Unexpected error in poller loop: %s", exc)

            try:
                await asyncio.sleep(self.poll_interval)
            except asyncio.CancelledError:
                break

    def get_status(self) -> Dict[str, Any]:
        """Return the current poller status and operational metrics."""
        return {
            "enabled": self.enabled,
            "running": self._running,
            "poll_interval_seconds": self.poll_interval,
            "prometheus_url": self.prometheus_url,
            "last_poll_time": self.last_poll_time.isoformat() if self.last_poll_time else None,
            "last_success_time": self.last_success_time.isoformat() if self.last_success_time else None,
            "last_error": self.last_error,
            "alerts_fetched_last_cycle": self.alerts_fetched_last_cycle,
            "alerts_ingested_last_cycle": self.alerts_ingested_last_cycle,
            "alerts_resolved_last_cycle": self.alerts_resolved_last_cycle,
            "total_polls": self.total_polls,
            "total_alerts_ingested": self.total_alerts_ingested,
            "total_alerts_resolved": self.total_alerts_resolved,
        }


# Global singleton instance for the Incident Engine application
poller = PrometheusAlertPoller()

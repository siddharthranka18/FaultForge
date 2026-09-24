import asyncio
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
from app.db.repository import is_alert_episode_ingested, get_all_ingested_episode_ids
from app.detection.detector import normalize_prometheus_alert
from app.incident.manager import handle_firing_alert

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
        self.total_polls: int = 0
        self.total_alerts_ingested: int = 0

        self._seen_episodes: Set[str] = set()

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
            self._seen_episodes.update(persisted)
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
            return body.get("data", {}).get("alerts", [])

    async def poll_cycle(self) -> Dict[str, Any]:
        """
        Execute a single polling cycle:
        1. Fetch active alerts from Prometheus.
        2. Filter only alerts with state='firing'.
        3. Deduplicate alert episodes using fingerprint/activeAt against seen set and DB.
        4. Ingest new firing alerts into the Incident Engine.
        """
        async with self._lock:
            self.total_polls += 1
            now = datetime.now(timezone.utc)
            self.last_poll_time = now
            self.alerts_fetched_last_cycle = 0
            self.alerts_ingested_last_cycle = 0

            try:
                alerts = await self._fetch_alerts()
                self.alerts_fetched_last_cycle = len(alerts)
                self.last_success_time = datetime.now(timezone.utc)
                self.last_error = None

                for alert in alerts:
                    state = str(alert.get("state", "")).lower()
                    # Only process firing alerts; ignore pending or inactive
                    if state != "firing":
                        continue

                    episode_id = self.compute_episode_id(alert)

                    # Deduplication check: in-memory or persisted in DB
                    if episode_id in self._seen_episodes:
                        continue

                    if is_alert_episode_ingested(episode_id):
                        self._seen_episodes.add(episode_id)
                        continue

                    # Normalize into AlertSignal
                    signal = normalize_prometheus_alert(alert, episode_id=episode_id)
                    if not signal.alert_name or not signal.service:
                        continue

                    # Ingest via existing incident manager
                    handle_firing_alert(signal)

                    self._seen_episodes.add(episode_id)
                    self.alerts_ingested_last_cycle += 1
                    self.total_alerts_ingested += 1

                logger.debug(
                    "Poll cycle complete. Fetched: %d, Ingested: %d",
                    self.alerts_fetched_last_cycle,
                    self.alerts_ingested_last_cycle,
                )

            except Exception as exc:
                self.last_error = str(exc)
                logger.warning("Prometheus alert poll failed: %s", exc)

            return {
                "fetched": self.alerts_fetched_last_cycle,
                "ingested": self.alerts_ingested_last_cycle,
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
            "total_polls": self.total_polls,
            "total_alerts_ingested": self.total_alerts_ingested,
        }


# Global singleton instance for the Incident Engine application
poller = PrometheusAlertPoller()

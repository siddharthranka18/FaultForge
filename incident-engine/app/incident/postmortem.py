from datetime import datetime, timezone
from typing import Any

from app.db.repository import (
    get_alerts_by_incident_id,
    get_evidence_by_incident_id,
    get_latest_incident_investigation,
    save_incident_investigation,
)
from app.incident.impact import build_impact
from app.incident.investigation_checks import summarize_investigation_checks
from app.investigation.models import InvestigationResult
from app.models.postmortem import (
    IncidentHistoryResponse,
    InvestigationCheck,
    PostmortemDiagnosis,
    PostmortemEvent,
    PostmortemEvidence,
    PostmortemRecovery,
    SavedDiagnosis,
)


def save_validated_diagnosis(result: InvestigationResult) -> bool:
    if result.cached:
        return True
    diagnosis = result.investigation
    if result.status != "success" or not result.validation.is_valid or diagnosis is None:
        return False

    evidence_ids = list(dict.fromkeys([
        *diagnosis.supporting_evidence_ids,
        *(citation.evidence_id for citation in diagnosis.supporting_evidence),
    ]))
    summary = SavedDiagnosis(
        completed_at=result.created_at,
        provider=result.provider,
        model=result.model,
        summary=diagnosis.suspected_root_cause,
        confidence=diagnosis.confidence.value,
        confidence_justification=diagnosis.confidence_justification,
        evidence_ids=evidence_ids,
        alternative_hypotheses=diagnosis.alternative_hypotheses,
        missing_evidence=diagnosis.missing_evidence,
        recommended_next_action=diagnosis.recommended_next_action,
    )
    snapshot = summary.model_dump(mode="json", exclude={"completed_at"})
    snapshot["checks"] = [check.model_dump(mode="json") for check in summarize_investigation_checks(result.investigation_trace)]
    if result.evidence_fingerprint:
        snapshot["evidence_fingerprint"] = result.evidence_fingerprint
    if result.token_usage:
        snapshot["token_usage"] = result.token_usage
    save_incident_investigation(result.incident_id, summary.completed_at, snapshot)
    return True


def _utc(timestamp: datetime) -> datetime:
    # Legacy incident and alert timestamps are stored as UTC without a time zone.
    return timestamp.replace(tzinfo=timezone.utc) if timestamp.tzinfo is None else timestamp.astimezone(timezone.utc)


def _diagnosis(saved: dict[str, Any] | None, evidence: list[dict[str, Any]]) -> PostmortemDiagnosis:
    if saved is None:
        return PostmortemDiagnosis(status="not_recorded", reason="No validated investigation summary was saved.")
    snapshot = SavedDiagnosis.model_validate(saved)
    citable_ids = {
        item["evidence_id"] for item in evidence
        if (item.get("metadata") or {}).get("success") is not False
    }
    if snapshot.summary.strip().casefold() == "inconclusive":
        snapshot.evidence_ids = [key for key in snapshot.evidence_ids if key in citable_ids]
        return PostmortemDiagnosis(status="inconclusive", investigation=snapshot)
    if not snapshot.evidence_ids or any(key not in citable_ids for key in snapshot.evidence_ids):
        return PostmortemDiagnosis(status="unsubstantiated", reason="The saved diagnosis lacks complete, reviewable evidence citations.")
    return PostmortemDiagnosis(status="reported", investigation=snapshot)


def _recovery(alert_name: str, resolved_at: datetime, evidence: list[dict[str, Any]]) -> PostmortemRecovery:
    for item in reversed(evidence):
        if (
            item["name"] != "service_recovery"
            or item["evidence_type"] != "timeline"
            or item["source"] != "smoke_suite"
            or _utc(item["timestamp"]) < resolved_at
        ):
            continue
        value = item["value"]
        if not isinstance(value, dict):
            continue
        service_check = value.get("service_check")
        if (
            value.get("alert_cleared") is True and value.get("alert_name") == alert_name
            and isinstance(service_check, str) and service_check.strip()
        ):
            return PostmortemRecovery(
                status="verified",
                verified_at=_utc(item["timestamp"]),
                checks=[service_check, f"Prometheus cleared {alert_name} before the recovery check completed."],
                evidence_id=item["evidence_id"],
            )
    return PostmortemRecovery(status="not_recorded")


def _investigation_checks(saved: dict[str, Any] | None, evidence: list[dict[str, Any]]) -> list[InvestigationCheck] | None:
    recorded = saved.get("checks") if saved else None
    if recorded is None:
        return None
    evidence_ids = {item["evidence_id"] for item in evidence if item["evidence_type"] == "diagnostic_check"}
    return [InvestigationCheck.model_validate({
        **check,
        "evidence_id": check.get("evidence_id") if check.get("evidence_id") in evidence_ids else None,
    }) for check in recorded]


def build_incident_history(incident: dict[str, Any]) -> IncidentHistoryResponse:
    incident_id = incident["incident_id"]
    detected_at = _utc(incident["detected_at"])
    resolved_at = _utc(incident["resolved_at"]) if incident["resolved_at"] else None
    saved = get_latest_incident_investigation(incident_id)
    records = [
        {**record, "timestamp": _utc(record["timestamp"])}
        for record in get_evidence_by_incident_id(incident_id)
    ]
    diagnosis = _diagnosis(saved, records)
    recovery = _recovery(incident["alert_name"], resolved_at, records) if resolved_at else PostmortemRecovery(status="not_recorded")

    timeline = [PostmortemEvent(kind="detected", timestamp=detected_at, summary="Incident opened.")]
    if resolved_at:
        timeline.append(PostmortemEvent(kind="resolved", timestamp=resolved_at, summary="Incident marked resolved."))
    timeline.extend(
        PostmortemEvent(
            kind="alert_observed", timestamp=_utc(alert["received_at"]),
            summary=f"{alert['alert_name']} observed as {alert['status']}.", alert_record_id=alert["id"],
        ) for alert in get_alerts_by_incident_id(incident_id)
    )
    evidence = []
    for record in records:
        item = PostmortemEvidence.model_validate(record)
        evidence.append(item)
        verified_recovery = item.evidence_id == recovery.evidence_id
        timeline.append(PostmortemEvent(
            kind="recovery_verified" if verified_recovery else "evidence_observed",
            timestamp=item.timestamp,
            summary="Service recovery and alert clearance verified." if verified_recovery else item.name,
            evidence_id=item.evidence_id,
        ))
    if saved:
        timeline.append(PostmortemEvent(
            kind="investigated", timestamp=_utc(saved["completed_at"]), summary="Latest saved investigation completed.",
        ))

    return IncidentHistoryResponse(
        incident_id=incident_id, service=incident["service"], alert_name=incident["alert_name"],
        title=incident["title"], description=incident["description"], status=incident["status"],
        severity=incident["severity"], detected_at=detected_at, resolved_at=resolved_at,
        occurrences=incident["occurrences"], timeline=sorted(timeline, key=lambda event: event.timestamp),
        evidence=evidence, diagnosis=diagnosis, recovery=recovery,
        impact=build_impact(incident["service"], incident["alert_name"], detected_at, resolved_at, records),
        investigation_checks=_investigation_checks(saved, records),
    )

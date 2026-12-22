"""The audit trail: what each decision was, and which rules made it.

Every stored transaction gets an audit record when the store scores it. Another
record is appended when an explanation is shown and what a reader sees has
changed since the last record: a different explanation source, or a different
decision. Repeat views of the same decision add nothing, so the trail stays
bounded while still showing every distinct thing that was shown.

Records are append-only. The repositories have no method to change or remove
one, the SQL store's triggers refuse ``UPDATE`` and ``DELETE`` on the audit
tables, and the API has no route that writes to them.

What-if scoring through ``POST /analyze`` is not audited: it scores a
transaction the caller describes, which no store holds.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Literal, Optional

from .models import AuditFlag, AuditRecord, RiskAssessment
from .registry_version import RegistryVersion

ExplanationKind = Literal["model", "template"]


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def audit_record(
    assessment: RiskAssessment,
    version: RegistryVersion,
    review_threshold: float,
    recorded_at: datetime,
    explanation_source: Optional[ExplanationKind] = None,
    destination_first_seen: Optional[bool] = None,
) -> AuditRecord:
    """A record of ``assessment`` exactly as scored: the same flags, in the same
    order, with the points the engine computed."""
    return AuditRecord(
        transaction_id=assessment.transaction_id,
        recorded_at=recorded_at,
        registry_version=version.version_id,
        registry_label=version.label,
        review_threshold=review_threshold,
        risk_score=assessment.risk_score,
        risk_level=assessment.risk_level,
        flags=tuple(
            AuditFlag(rule=f.rule, severity=f.severity, weight=f.weight, points=f.points, detail=f.detail)
            for f in assessment.flags
        ),
        explanation_source=explanation_source,
        destination_first_seen=destination_first_seen,
    )


def _decision(record: AuditRecord) -> tuple:
    return (record.registry_version, record.review_threshold, record.risk_score, record.risk_level, record.flags,
            record.destination_first_seen)


_RECORDING = threading.Lock()


def record_explanation(repo, assessment: RiskAssessment, source: ExplanationKind) -> Optional[AuditRecord]:
    """Append a record for an explanation shown with ``assessment``, unless the
    latest record already shows the same decision with the same source.
    Returns the new record, or ``None`` when nothing was appended."""
    txn = repo.get_transaction(assessment.transaction_id)
    candidate = audit_record(assessment, repo.registry_version, repo.review_threshold, repo.now(), source,
                             txn.destination_first_seen if txn is not None else None)
    with _RECORDING:  # two readers of one transaction must not both append
        trail = repo.list_audit(assessment.transaction_id)
        latest = trail[-1] if trail else None
        if latest is not None and latest.explanation_source == source and _decision(latest) == _decision(candidate):
            return None
        return repo.append_audit(candidate)

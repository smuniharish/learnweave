"""Pure temporal computations: schedules, decay and freshness."""

from __future__ import annotations

from datetime import UTC
from typing import TYPE_CHECKING

from learnweave.knowledge.models import FreshnessAssessment, FreshnessState, TemporalValidity

if TYPE_CHECKING:
    from datetime import datetime

    from learnweave.config import TemporalConfig
    from learnweave.knowledge.models import KnowledgeArtifact


def schedule(
    config: TemporalConfig,
    artifact: KnowledgeArtifact,
    *,
    now: datetime,
) -> TemporalValidity:
    """Return the temporal validity of a newly validated version of ``artifact``.

    Validation sets ``last_validated_at`` and the next ``review_after`` from
    the volatility profile; validity bounds and explicit expiry are kept.
    """
    current = artifact.temporal
    interval = config.profiles[artifact.volatility].review_interval
    return current.evolve(last_validated_at=now, review_after=now.astimezone(UTC) + interval)


def assess_freshness(
    config: TemporalConfig, artifact: KnowledgeArtifact, *, at: datetime
) -> FreshnessAssessment:
    """Assess the temporal state of an artifact version at ``at``.

    Review intervals, decay, validity bounds and explicit expiry are
    evaluated independently. Knowledge is stale when its decay weight falls
    below one half; stale knowledge may still be true.
    """
    temporal = artifact.temporal
    profile = config.profiles[artifact.volatility]
    # Recording a new version is not a confirmation, so it never refreshes knowledge.
    instant = at.astimezone(UTC)
    anchor = (temporal.last_validated_at or artifact.created_at).astimezone(UTC)
    decay = 0.5 ** (
        max((instant - anchor).total_seconds(), 0.0) / profile.half_life.total_seconds()
    )
    newest = artifact.evidence.newest_evidence_at
    evidence_age = (
        None
        if newest is None
        else max((instant - newest.astimezone(UTC)).total_seconds(), 0.0) / 86_400
    )
    review_due = temporal.review_after is not None and instant >= temporal.review_after
    reasons: list[str] = []
    if temporal.expires_at is not None and instant >= temporal.expires_at:
        state = FreshnessState.EXPIRED
        reasons.append("past its explicit expiry")
    elif temporal.valid_from is not None and instant < temporal.valid_from:
        state = FreshnessState.NOT_YET_VALID
        reasons.append("before its validity period")
    elif temporal.valid_until is not None and instant >= temporal.valid_until:
        state = FreshnessState.NO_LONGER_VALID
        reasons.append("after its validity period")
    elif decay < 0.5:
        state = FreshnessState.STALE
        reasons.append("not confirmed within its decay half-life; stale does not mean false")
    elif review_due:
        state = FreshnessState.REVIEW_DUE
        reasons.append("scheduled review is due")
    else:
        state = FreshnessState.FRESH
    if review_due and state is not FreshnessState.REVIEW_DUE:
        reasons.append("scheduled review is due")
    return FreshnessAssessment(
        state=state,
        decay_weight=round(decay, 6),
        evidence_age_days=None if evidence_age is None else round(evidence_age, 3),
        review_due=review_due,
        reasons=tuple(reasons),
        assessed_at=at,
    )

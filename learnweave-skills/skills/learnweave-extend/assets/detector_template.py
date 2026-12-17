"""Template: a custom LearnWeave pattern detector.

Copy this file into your project, rename the class and replace the grouping
rule in `detect`. The example groups support tickets by the queue they were
routed to and reports queues whose tickets were usually resolved.

Wire it in with ``Components(detectors=(QueueResolutionDetector(), ...))``.
Passing ``detectors`` replaces the built-in set, so list every detector you
still want, for example ``ProcedureDetector()`` from ``learnweave.intelligence``.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, override

from learnweave.core import Condition, ConditionOperator
from learnweave.experiences import OutcomeStatus
from learnweave.intelligence import (
    Detection,
    PatternDetector,
    PatternDraft,
    PatternType,
    StabilityAssessment,
    SupportStatistics,
)
from learnweave.knowledge import KnowledgeType

if TYPE_CHECKING:
    from collections.abc import Sequence

    from learnweave.experiences import ExperienceView
    from learnweave.intelligence import DetectionContext

DECIDED = {OutcomeStatus.SUCCESS, OutcomeStatus.FAILURE, OutcomeStatus.PARTIAL}
MIN_RATE = 0.8

# One decided ticket: the view and whether it was resolved.
Run = tuple["ExperienceView", bool]


class QueueResolutionDetector(PatternDetector):
    """Report queues where routed tickets were resolved at least `MIN_RATE` of the time."""

    name = "queue-resolution"

    @override
    def detect(self, context: DetectionContext) -> list[PatternDraft]:
        groups: dict[str, list[Run]] = defaultdict(list)
        for view in context.views:  # oldest first, which keeps the output deterministic
            queue = view.experience.context.get("queue")
            outcome = view.outcome
            if isinstance(queue, str) and outcome is not None and outcome.status in DECIDED:
                groups[queue].append((view, outcome.status is OutcomeStatus.SUCCESS))
        drafts = []
        for queue in sorted(groups):
            runs = groups[queue]
            if len(runs) >= context.discovery_support and _rate(runs) >= MIN_RATE:
                drafts.append(self._draft(queue, runs, context))
        return drafts

    def _draft(self, queue: str, runs: Sequence[Run], context: DetectionContext) -> PatternDraft:
        resolved = [view.experience.id for view, ok in runs if ok]
        failed = [view.experience.id for view, ok in runs if not ok]
        sources = sorted({view.experience.provenance.source_id for view, _ in runs})
        half = len(runs) // 2
        early, late = _rate(runs[:half]), _rate(runs[half:])
        return PatternDraft(
            # The signature identifies the pattern across runs: keep it stable.
            signature=("queue", queue),
            type=PatternType.SUCCESS,
            subject=f"tickets routed to {queue}",
            # Describe what was observed. Never claim that the queue caused the result.
            claim=f"Tickets routed to {queue} were resolved in {len(resolved)} of {len(runs)} runs.",
            explanation=f"Counted decided outcomes of tickets whose context.queue is {queue}.",
            representation={"queue": queue},
            # The condition tells retrieval where this knowledge applies.
            conditions=(Condition(attribute="queue", operator=ConditionOperator.EQ, value=queue),),
            # Reference experiences by id; LearnWeave tracks every one for deletion.
            experience_ids=tuple(resolved),
            counter_experience_ids=tuple(failed),
            support=SupportStatistics(
                sample_size=len(runs),
                matches=len(resolved),
                rate=len(resolved) / len(runs),
                independent_sources=len(sources),
                sources=tuple(sources),
            ),
            stability=StabilityAssessment(
                early_rate=early,
                late_rate=late,
                drift=abs(late - early),
                stable=abs(late - early) < context.drift_threshold,
            ),
            detection=Detection(detector=self.name, method="resolution-rate"),
            knowledge_type=KnowledgeType.STRATEGIC,
            first_observed=runs[0][0].experience.occurred_at,
            last_observed=runs[-1][0].experience.occurred_at,
        )


def _rate(runs: Sequence[Run]) -> float:
    return sum(ok for _, ok in runs) / len(runs) if runs else 0.0

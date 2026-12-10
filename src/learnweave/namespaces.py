"""Domain namespaces of the `LearnWeave` facade.

Each namespace exposes only request-based public operations; the services
behind them keep their internal hooks private.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from learnweave.consumption.service import (
        ConsumptionService,
        ReconcileIndexRequest,
        ReconcileReport,
        RetrievedKnowledge,
        RetrieveKnowledgeRequest,
    )
    from learnweave.core.runtime import (
        AuditEvent,
    )
    from learnweave.evaluation.service import (
        Effectiveness,
        EffectivenessRequest,
        EvaluateLearningRequest,
        EvaluationService,
        LearningEvaluation,
        RecordUsageRequest,
        UsageRecorded,
    )
    from learnweave.evidence.service import (
        AssessEvidenceRequest,
        EvidenceReport,
        EvidenceService,
        RecordEvidenceRequest,
        RecordEvidenceResult,
    )
    from learnweave.experiences.models import (
        DeletionEvent,
        ExperienceView,
        Observation,
        Outcome,
    )
    from learnweave.experiences.requests import (
        CorrectExperienceRequest,
        DeleteExperiencesRequest,
        DeletionEventsRequest,
        DeletionImpact,
        DeliverDeletionEventsRequest,
        DeliveryReport,
        ExperienceInterpretation,
        GetExperienceRequest,
        IngestExperiencesRequest,
        IngestExperiencesResult,
        InterpretExperienceRequest,
        ListExperiencesRequest,
        RecordObservationRequest,
        RecordOutcomeRequest,
        VerifyObservationRequest,
    )
    from learnweave.experiences.service import (
        ExperienceService,
    )
    from learnweave.governance.service import (
        AuditTrailRequest,
        ChangeLifecycleRequest,
        GovernanceService,
        ReviewKnowledgeRequest,
        ReviewQueueRequest,
        ReviewSummary,
        ReviewSummaryRequest,
        SupersedeKnowledgeRequest,
    )
    from learnweave.intelligence.models import (
        Pattern,
    )
    from learnweave.intelligence.service import (
        DiscoverPatternsRequest,
        DiscoveryResult,
        ExplainPatternRequest,
        GetPatternRequest,
        ListPatternsRequest,
        PatternExplanation,
        PatternHistoryRequest,
        PatternService,
        RetirePatternRequest,
    )
    from learnweave.knowledge.models import (
        ApplicabilityAssessment,
        FreshnessAssessment,
        KnowledgeArtifact,
        KnowledgeCandidate,
    )
    from learnweave.knowledge.service import (
        ApplicabilityRequest,
        GetKnowledgeRequest,
        KnowledgeAsOfRequest,
        KnowledgeHistoryRequest,
        KnowledgeService,
        ListKnowledgeRequest,
    )
    from learnweave.learning.service import (
        LearningService,
        ListCandidatesRequest,
        ProposeKnowledgeRequest,
        SynthesisResult,
        SynthesizeKnowledgeRequest,
    )
    from learnweave.orchestration.service import (
        GetRunRequest,
        LearningRun,
        ListRunsRequest,
        OrchestrationService,
        RunLearningRequest,
    )
    from learnweave.skills.models import (
        SkillEligibility,
        SkillLink,
        SkillOpportunity,
        SkillPromotionProposal,
    )
    from learnweave.skills.service import (
        DecideProposalRequest,
        IdentifyOpportunitiesRequest,
        ListOpportunitiesRequest,
        ListProposalsRequest,
        ListSkillLinksRequest,
        PromoteSkillRequest,
        PromotionResult,
        ProposeSkillRequest,
        ReconcileSkillsRequest,
        SkillCapabilityStatus,
        SkillCapabilityStatusRequest,
        SkillEligibilityRequest,
        SkillReconcileReport,
        SkillService,
    )
    from learnweave.temporal.service import (
        DueReview,
        DueReviewsRequest,
        FreshnessRequest,
        ReassessKnowledgeRequest,
        Reassessment,
        ReassessmentHistoryRequest,
        ReassessmentResult,
        TemporalService,
    )


class ExperienceNamespace:
    """Experiences, observations and outcomes."""

    def __init__(self, experiences: ExperienceService) -> None:
        self._experiences = experiences

    async def ingest(self, request: IngestExperiencesRequest) -> IngestExperiencesResult:
        """Ingest experiences idempotently.

        Re-submitting an experience with the same source and external id, or
        identical content, returns ``duplicate``. Different content under the
        same external id returns ``conflict`` and is not stored.

        Raises:
            InvalidRequestError: The batch exceeds the configured limit.
        """
        return await self._experiences.ingest(request)

    async def correct(self, request: CorrectExperienceRequest) -> ExperienceView:
        """Record a correcting experience; the original stays unchanged.

        Raises:
            NotFoundError: The experience does not exist in the scope.
            InvalidRequestError: The experience was already corrected.
        """
        return await self._experiences.correct(request)

    async def record_observation(self, request: RecordObservationRequest) -> Observation:
        """Add an observation to an experience.

        Raises:
            NotFoundError: The experience does not exist in the scope.
        """
        return await self._experiences.record_observation(request)

    async def verify_observation(self, request: VerifyObservationRequest) -> Observation:
        """Record a verification decision as a superseding observation.

        Raises:
            NotFoundError: The observation does not exist in the scope.
            InvalidRequestError: The observation was already superseded, or an
                inferred observation would become verified without direct evidence.
        """
        return await self._experiences.verify_observation(request)

    async def record_outcome(self, request: RecordOutcomeRequest) -> Outcome:
        """Record or correct the canonical outcome of an experience.

        Raises:
            NotFoundError: The experience or superseded outcome does not exist.
            InvalidRequestError: A canonical outcome exists and ``supersedes``
                does not name it.
        """
        return await self._experiences.record_outcome(request)

    async def get(self, request: GetExperienceRequest) -> ExperienceView:
        """Return an experience with its current observations and outcome.

        Raises:
            NotFoundError: The experience does not exist in the scope.
        """
        return await self._experiences.get(request)

    async def list(self, request: ListExperiencesRequest) -> tuple[ExperienceView, ...]:
        """Return experiences matching the request, newest first."""
        return await self._experiences.list(request)

    async def interpret(self, request: InterpretExperienceRequest) -> ExperienceInterpretation:
        """Draft a structured experience from unstructured text.

        Uses the configured model when available and falls back to a
        deterministic draft otherwise. The draft is never ingested
        automatically, and every extracted observation is unverified.
        """
        return await self._experiences.interpret(request)

    async def delete(self, request: DeleteExperiencesRequest) -> DeletionImpact:
        """Delete experiences with their observations and outcomes.

        Knowledge derived from them is flagged for reassessment and an audit
        event records the deletion without copying deleted content. With an
        event sink configured, a durable, content-free ``experience.deleted``
        event is stored in the same transaction and delivered until the sink
        acknowledges it.
        """
        return await self._experiences.delete(request)

    async def deletion_events(self, request: DeletionEventsRequest) -> tuple[DeletionEvent, ...]:
        """Return durable ``experience.deleted`` events, by default the pending ones."""
        return await self._experiences.deletion_events(request)

    async def deliver_deletion_events(
        self, request: DeliverDeletionEventsRequest
    ) -> DeliveryReport:
        """Retry delivery of pending ``experience.deleted`` events, oldest first.

        Call it periodically, for example after a restart or once the event
        sink recovers; an event is marked delivered only after the sink
        acknowledged it, so it may be delivered more than once.
        """
        return await self._experiences.deliver_deletion_events(request)


class EvidenceNamespace:
    """Evidence recording and assessment."""

    def __init__(self, evidence: EvidenceService) -> None:
        self._evidence = evidence

    async def record(self, request: RecordEvidenceRequest) -> RecordEvidenceResult:
        """Record evidence idempotently and reassess affected knowledge.

        The same evidence submitted twice receives the same identifier and is
        stored once.
        """
        return await self._evidence.record(request)

    async def assess(self, request: AssessEvidenceRequest) -> EvidenceReport:
        """Return the evidence about a subject with its assessment."""
        return await self._evidence.assess(request)


class PatternNamespace:
    """Pattern discovery and pattern lifecycle."""

    def __init__(self, patterns: PatternService) -> None:
        self._patterns = patterns

    async def discover(self, request: DiscoverPatternsRequest) -> DiscoveryResult:
        """Detect patterns, version changed ones and retire unsupported ones."""
        return await self._patterns.discover(request)

    async def get(self, request: GetPatternRequest) -> Pattern:
        """Return the current or a specific version of a pattern.

        Raises:
            NotFoundError: The pattern or version does not exist in the scope.
        """
        return await self._patterns.get(request)

    async def list(self, request: ListPatternsRequest) -> tuple[Pattern, ...]:
        """Return patterns matching the request."""
        return await self._patterns.list(request)

    async def history(self, request: PatternHistoryRequest) -> tuple[Pattern, ...]:
        """Return every version of a pattern, oldest first."""
        return await self._patterns.history(request)

    async def retire(self, request: RetirePatternRequest) -> Pattern:
        """Retire or supersede a pattern; its history is preserved.

        Raises:
            NotFoundError: The pattern or its replacement does not exist.
            InvalidRequestError: The pattern is already retired or superseded.
        """
        return await self._patterns.retire(request)

    async def explain(self, request: ExplainPatternRequest) -> PatternExplanation:
        """Return a plain-language explanation of a pattern."""
        return await self._patterns.explain(request)


class KnowledgeNamespace:
    """Authoritative knowledge reads and governed retrieval."""

    def __init__(self, knowledge: KnowledgeService, consumption: ConsumptionService) -> None:
        self._knowledge = knowledge
        self._consumption = consumption

    async def get(self, request: GetKnowledgeRequest) -> KnowledgeArtifact:
        """Return the current or a specific version.

        Raises:
            NotFoundError: The knowledge or version does not exist in the scope.
        """
        return await self._knowledge.get(request)

    async def history(self, request: KnowledgeHistoryRequest) -> tuple[KnowledgeArtifact, ...]:
        """Return every version, oldest first."""
        return await self._knowledge.history(request)

    async def as_of(self, request: KnowledgeAsOfRequest) -> KnowledgeArtifact:
        """Return the version that was current at ``recorded_at``.

        Raises:
            NotFoundError: The knowledge did not exist yet at that time.
        """
        return await self._knowledge.as_of(request)

    async def list(self, request: ListKnowledgeRequest) -> tuple[KnowledgeArtifact, ...]:
        """Return current knowledge matching the request, most recently changed first."""
        return await self._knowledge.list(request)

    async def applicability(self, request: ApplicabilityRequest) -> ApplicabilityAssessment:
        """Check the current version's applicability conditions against a context."""
        return await self._knowledge.applicability(request)

    async def retrieve(self, request: RetrieveKnowledgeRequest) -> RetrievedKnowledge:
        """Retrieve through RetrievalLoom and return only authoritatively qualified knowledge."""
        return await self._consumption.retrieve(request)

    async def reconcile_index(self, request: ReconcileIndexRequest) -> ReconcileReport:
        """Index every active artifact at its current version and remove everything else."""
        return await self._consumption.reconcile(request)


class LearningNamespace:
    """Knowledge synthesis and learning runs."""

    def __init__(self, learning: LearningService, orchestration: OrchestrationService) -> None:
        self._learning = learning
        self._orchestration = orchestration

    async def run(self, request: RunLearningRequest) -> LearningRun:
        """Run the stages of ``request.kind`` under the run timeout.

        Runs in the same scope are serialized. Cancellation is recorded and
        re-raised; a timeout ends the run as partial or failed.
        """
        return await self._orchestration.run(request)

    async def get_run(self, request: GetRunRequest) -> LearningRun:
        """Return one run."""
        return await self._orchestration.get(request)

    async def runs(self, request: ListRunsRequest) -> list[LearningRun]:
        """Return runs, newest first."""
        return await self._orchestration.runs(request)

    async def synthesize(self, request: SynthesizeKnowledgeRequest) -> SynthesisResult:
        """Create or revise knowledge from eligible patterns."""
        return await self._learning.synthesize(request)

    async def propose(self, request: ProposeKnowledgeRequest) -> KnowledgeArtifact:
        """Record a human-authored claim and route it through governance."""
        return await self._learning.propose(request)

    async def candidates(self, request: ListCandidatesRequest) -> tuple[KnowledgeCandidate, ...]:
        """Return knowledge candidates, newest first."""
        return await self._learning.candidates(request)


class GovernanceNamespace:
    """Review, lifecycle, supersession and audit."""

    def __init__(self, governance: GovernanceService) -> None:
        self._governance = governance

    async def review_queue(self, request: ReviewQueueRequest) -> tuple[KnowledgeArtifact, ...]:
        """Return knowledge pending review, oldest change first."""
        return await self._governance.review_queue(request)

    async def review(self, request: ReviewKnowledgeRequest) -> KnowledgeArtifact:
        """Apply a human review decision.

        Approval re-checks the current evidence against policy; a reviewer
        cannot approve knowledge whose evidence no longer meets it.

        Raises:
            ConflictError: The knowledge changed since the reviewer saw it.
            GovernanceError: The knowledge is not pending review, or its
                evidence no longer meets policy.
        """
        return await self._governance.review(request)

    async def change(self, request: ChangeLifecycleRequest) -> KnowledgeArtifact:
        """Apply a lifecycle action.

        Reactivation re-checks the evidence and refuses knowledge with
        critical contradictions.

        Raises:
            GovernanceError: The action is not permitted from the current
                status, or reactivation is not supported by the evidence.
        """
        return await self._governance.change(request)

    async def supersede(self, request: SupersedeKnowledgeRequest) -> KnowledgeArtifact:
        """Mark knowledge superseded by a validated or active replacement.

        Raises:
            GovernanceError: The replacement is not usable or the knowledge
                cannot be superseded from its status.
        """
        return await self._governance.supersede(request)

    async def audit_trail(self, request: AuditTrailRequest) -> tuple[AuditEvent, ...]:
        """Return the audit events of a subject, oldest first."""
        return await self._governance.audit_trail(request)

    async def review_summary(self, request: ReviewSummaryRequest) -> ReviewSummary:
        """Summarise knowledge for a reviewer; the summary never changes its status."""
        return await self._governance.review_summary(request)


class TemporalNamespace:
    """Freshness, review schedules and reassessment."""

    def __init__(self, temporal: TemporalService) -> None:
        self._temporal = temporal

    async def freshness(self, request: FreshnessRequest) -> FreshnessAssessment:
        """Return the temporal state of the current version of knowledge."""
        return await self._temporal.freshness(request)

    async def due(self, request: DueReviewsRequest) -> tuple[DueReview, ...]:
        """Return governed knowledge that needs temporal attention, most urgent first."""
        return await self._temporal.due(request)

    async def history(self, request: ReassessmentHistoryRequest) -> tuple[Reassessment, ...]:
        """Return the reassessments of knowledge, oldest first."""
        return await self._temporal.history(request)

    async def reassess(self, request: ReassessKnowledgeRequest) -> ReassessmentResult:
        """Reassess knowledge; changes create new versions and never erase history."""
        return await self._temporal.reassess(request)


class EvaluationNamespace:
    """Usage, effectiveness and learning health."""

    def __init__(self, evaluation: EvaluationService) -> None:
        self._evaluation = evaluation

    async def record_usage(self, request: RecordUsageRequest) -> UsageRecorded:
        """Record usage and trigger a review when applied knowledge fails too often.

        Raises:
            NotFoundError: The knowledge version does not exist.
        """
        return await self._evaluation.record_usage(request)

    async def effectiveness(self, request: EffectivenessRequest) -> Effectiveness:
        """Return the effectiveness of the current version of knowledge."""
        return await self._evaluation.effectiveness(request)

    async def evaluate(self, request: EvaluateLearningRequest) -> LearningEvaluation:
        """Summarise learning health in a scope."""
        return await self._evaluation.evaluate(request)


class SkillNamespace:
    """Skill opportunities, proposals and AGSkillManager synchronization."""

    def __init__(self, skills: SkillService) -> None:
        self._skills = skills

    async def status(self, request: SkillCapabilityStatusRequest) -> SkillCapabilityStatus:
        """Report the capability state without importing AGSkillManager."""
        return await self._skills.status(request)

    async def eligibility(self, request: SkillEligibilityRequest) -> SkillEligibility:
        """Assess whether the current version of knowledge qualifies for promotion."""
        return await self._skills.eligibility(request)

    async def identify(self, request: IdentifyOpportunitiesRequest) -> list[SkillOpportunity]:
        """Assess active knowledge and record one opportunity per knowledge version.

        Raises:
            SkillManagementDisabledError: Skills are disabled and opportunities
                are not retained while disabled.
        """
        return await self._skills.identify(request)

    async def opportunities(self, request: ListOpportunitiesRequest) -> list[SkillOpportunity]:
        """List recorded opportunities."""
        return await self._skills.opportunities(request)

    async def propose(self, request: ProposeSkillRequest) -> SkillPromotionProposal:
        """Build, or return the existing, proposal for the current knowledge version.

        Raises:
            SkillManagementDisabledError: Skill management is disabled.
            ConflictError: The knowledge moved past ``expected_version``.
            GovernanceError: The knowledge is not eligible.
        """
        return await self._skills.propose(request)

    async def proposals(self, request: ListProposalsRequest) -> list[SkillPromotionProposal]:
        """List proposals, optionally by approval state."""
        return await self._skills.proposals(request)

    async def decide(self, request: DecideProposalRequest) -> SkillPromotionProposal:
        """Approve or reject a proposal waiting for approval.

        Raises:
            InvalidRequestError: A model attempted to decide.
            GovernanceError: The proposal is not waiting for approval.
        """
        return await self._skills.decide(request)

    async def promote(self, request: PromoteSkillRequest) -> PromotionResult:
        """Register an approved proposal in AGSkillManager and publish it.

        Raises:
            SkillManagementDisabledError: Skill management is disabled.
            OptionalDependencyError: AGSkillManager is not installed.
            GovernanceError: The proposal is not approved, or its knowledge changed.
        """
        return await self._skills.promote(request)

    async def links(self, request: ListSkillLinksRequest) -> list[SkillLink]:
        """List knowledge-to-skill links."""
        return await self._skills.links(request)

    async def reconcile(self, request: ReconcileSkillsRequest) -> SkillReconcileReport:
        """Retry outstanding actions, apply missed withdrawals and verify skills still exist."""
        return await self._skills.reconcile(request)


__all__ = [
    "EvaluationNamespace",
    "EvidenceNamespace",
    "ExperienceNamespace",
    "GovernanceNamespace",
    "KnowledgeNamespace",
    "LearningNamespace",
    "PatternNamespace",
    "SkillNamespace",
    "TemporalNamespace",
]

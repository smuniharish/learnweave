"""Learning and Knowledge Synthesis: from eligible patterns and proposals to governed knowledge."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Self

from pydantic import AwareDatetime, Field, model_validator
from pydantic_core import to_jsonable_python

from learnweave.core.models import (
    Condition,
    Context,
    FrozenModel,
    Identifier,
    Label,
    Payload,
    Provenance,
    ProvenanceOrigin,
    Request,
    RiskLevel,
    Scope,
    SourceKind,
    Text,
    Volatility,
    fingerprint,
    stable_id,
)
from learnweave.core.runtime import Action
from learnweave.errors import (
    AccessDeniedError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
from learnweave.evidence.models import Evidence, EvidenceInput
from learnweave.experiences.models import deletions
from learnweave.governance.policy import revised_status, routed_status
from learnweave.integrations.assistant import DraftedClaim
from learnweave.intelligence.models import Pattern, PatternMembership, PatternStatus, PatternType
from learnweave.knowledge.ledger import Chain, Transition
from learnweave.knowledge.models import (
    CandidateState,
    KnowledgeArtifact,
    KnowledgeCandidate,
    SynthesisMethod,
    TemporalValidity,
)
from learnweave.knowledge.types import KnowledgeStatus, KnowledgeType
from learnweave.repositories.base import Store

if TYPE_CHECKING:
    from collections.abc import Iterable

    from learnweave.core.models import ModelProvenance
    from learnweave.core.runtime import Runtime
    from learnweave.governance.policy import Assessor, PolicyCheck
    from learnweave.integrations.assistant import ModelAssistant
    from learnweave.knowledge.ledger import KnowledgeLedger

_METHODS: dict[PatternType, SynthesisMethod] = {
    PatternType.FREQUENCY: SynthesisMethod.FREQUENCY_ANALYSIS,
    PatternType.TREND: SynthesisMethod.TREND_ANALYSIS,
    PatternType.SEQUENCE: SynthesisMethod.PATTERN_MINING,
    PatternType.RECOVERY: SynthesisMethod.PATTERN_MINING,
    PatternType.TEMPORAL: SynthesisMethod.TEMPORAL_ANALYSIS,
    PatternType.CONSTRAINT: SynthesisMethod.DETERMINISTIC_RULE,
}
_POLARITY_KEYS = ("polarity", "outcome")


class SynthesizeKnowledgeRequest(Request):
    """Synthesize knowledge from patterns that are eligible for synthesis.

    Attributes:
        scope: Scope to synthesize in.
        pattern_ids: Only these patterns; empty selects every eligible pattern.
        model_wording: Let the configured model reword claims for readers.
            The wording carries no evidential weight and is validated locally.
    """

    scope: Scope
    pattern_ids: Annotated[frozenset[Identifier], Field(max_length=10_000)] = frozenset()
    model_wording: bool = False


class SynthesisResult(FrozenModel):
    """Outcome of a synthesis pass.

    Attributes:
        created: Artifacts created.
        revised: Artifacts that received a new version from a newer pattern version.
        unchanged: Artifacts already synthesized from the current pattern version.
        resumed: Artifacts from the current pattern version whose entry into
            governance had not completed and was resumed.
        skipped: Patterns skipped, with the reason.
    """

    created: tuple[str, ...] = ()
    revised: tuple[str, ...] = ()
    unchanged: tuple[str, ...] = ()
    resumed: tuple[str, ...] = ()
    skipped: dict[str, str] = {}


class ProposeKnowledgeRequest(Request):
    """Propose human- or system-authored knowledge backed by explicit evidence.

    The proposal is assessed and governed exactly like synthesized knowledge;
    authorship alone never validates it. Model-derived content, whatever
    source kind it declares, cannot be proposed. Repeating a proposal returns
    the existing knowledge, resuming its entry into governance if needed.

    Attributes:
        scope: Scope of the knowledge.
        claim: The claim.
        knowledge_type: Knowledge dimension.
        subject: What the claim is about.
        explanation: Why the claim is believed.
        category: Optional free-form category.
        representation: Structured reusable representation, such as steps.
        conditions: Applicability conditions.
        dependencies: Environment attributes the claim depends on.
        evidence: New evidence to record with the proposal; it is recorded
            about the proposed knowledge, so ``subject_ids`` may be omitted.
        evidence_ids: Existing evidence records supporting the claim.
        experience_ids: Experiences the claim is based on.
        risk: Consequence of acting on the claim incorrectly.
        volatility: Expected rate of change.
        valid_from: Start of validity in the world.
        valid_until: End of validity in the world.
        expires_at: Explicit hard expiry.
        provenance: Author of the claim; must not be model-derived. Human
            authorship is refused when the authenticated principal is
            identified as something other than a human.
    """

    scope: Scope
    claim: Text
    knowledge_type: KnowledgeType
    subject: Label
    explanation: Text
    category: Label | None = None
    representation: Payload = {}
    conditions: Annotated[tuple[Condition, ...], Field(max_length=50)] = ()
    dependencies: Context = {}
    evidence: Annotated[tuple[EvidenceInput, ...], Field(max_length=1_000)] = ()
    evidence_ids: Annotated[tuple[Identifier, ...], Field(max_length=1_000)] = ()
    experience_ids: Annotated[tuple[Identifier, ...], Field(max_length=1_000)] = ()
    risk: RiskLevel = RiskLevel.MEDIUM
    volatility: Volatility = Volatility.MODERATE
    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    expires_at: AwareDatetime | None = None
    provenance: Provenance

    @model_validator(mode="after")
    def _human_authored(self) -> Self:
        if self.provenance.model_derived:
            raise ValueError(
                "model-derived content cannot be proposed as knowledge; "
                "a person or system must author it"
            )
        if not self.evidence and not self.evidence_ids:
            raise ValueError("a knowledge proposal requires evidence")
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("valid_until must be after valid_from")
        return self


class ListCandidatesRequest(Request):
    """List knowledge candidates of a scope."""

    scope: Scope
    states: frozenset[CandidateState] = frozenset()
    limit: Annotated[int, Field(ge=1, le=10_000)] = 200


class LearningService:
    """Turns eligible patterns and evidence-backed proposals into governed knowledge."""

    def __init__(
        self,
        runtime: Runtime,
        ledger: KnowledgeLedger,
        assessor: Assessor,
        assistant: ModelAssistant | None,
    ) -> None:
        self._runtime = runtime
        self._ledger = ledger
        self._assessor = assessor
        self._assistant = assistant

    async def synthesize(self, request: SynthesizeKnowledgeRequest) -> SynthesisResult:
        """Create or revise knowledge from eligible patterns."""
        runtime = self._runtime
        await runtime.authorize(
            request.principal, request.scope, Action.LEARN, "learning.synthesize"
        )
        patterns = await runtime.store.find(
            Pattern, request.scope, field="status", value=PatternStatus.ELIGIBLE_FOR_SYNTHESIS.value
        )
        if request.pattern_ids:
            patterns = [pattern for pattern in patterns if pattern.id in request.pattern_ids]
            for missing in sorted(request.pattern_ids - {pattern.id for pattern in patterns}):
                await self._require_pattern(request.scope, missing)
        created: list[str] = []
        revised: list[str] = []
        unchanged: list[str] = []
        resumed: list[str] = []
        skipped: dict[str, str] = {}
        actor = request.principal or "learnweave"
        deleted = await deletions(runtime.store, request.scope)
        members: dict[str, list[str]] = {}
        if deleted.experiences:
            for membership in await runtime.store.find_any(
                PatternMembership,
                request.scope,
                field="experience",
                values=list(deleted.experiences),
            ):
                members.setdefault(membership.pattern_id, []).append(membership.experience_id)
        for pattern in patterns:
            refs = (*pattern.experience_ids, *members.get(pattern.id, ()))
            if deleted.withdraws(refs, pattern.updated_at):
                skipped[pattern.id] = (
                    "the pattern relies on deleted experiences; discover patterns again"
                )
                continue
            existing = await self._ledger.find(request.scope, field="pattern", value=pattern.id)
            live = [artifact for artifact in existing if not artifact.status.is_terminal]
            current = [
                artifact
                for artifact in existing
                if pattern.version_id in artifact.source_pattern_ids
            ]
            if current:
                for artifact in current:
                    if artifact.status is KnowledgeStatus.CANDIDATE:
                        await self._resume(artifact, actor)
                        resumed.append(artifact.id)
                    else:
                        unchanged.append(artifact.id)
                continue
            wording = await self._wording(pattern, enabled=request.model_wording)
            if live:
                revised.append(await self._revise(live[0], pattern, wording, actor))
            else:
                previous = max(existing, key=lambda artifact: artifact.version, default=None)
                created.append(await self._create(pattern, wording, actor, supersedes=previous))
        return SynthesisResult(
            created=tuple(created),
            revised=tuple(revised),
            unchanged=tuple(dict.fromkeys(unchanged)),
            resumed=tuple(resumed),
            skipped=skipped,
        )

    async def propose(self, request: ProposeKnowledgeRequest) -> KnowledgeArtifact:
        """Record an authored claim and route it through governance.

        Repeating an identical proposal returns the existing knowledge and
        resumes its entry into governance if an earlier attempt stopped
        early; a different proposal of the same claim is refused.

        Raises:
            AccessDeniedError: Human authorship is claimed by a principal the
                access policy identifies as something other than a human.
            InvalidRequestError: The claim was already proposed differently.
            NotFoundError: Referenced evidence does not exist.
        """
        runtime = self._runtime
        await runtime.authorize(request.principal, request.scope, Action.WRITE, "learning.propose")
        human = request.provenance.origin is ProvenanceOrigin.HUMAN_AUTHORED
        if human and request.principal is not None:
            identity = await runtime.identify(request.principal)
            if identity is not None and identity.kind is not SourceKind.HUMAN:
                raise AccessDeniedError(
                    f"a {identity.kind.value} principal cannot propose human-authored knowledge"
                )
        now = runtime.clock()
        artifact_id = stable_id("kn", request.scope.key, "proposal", request.claim, request.subject)
        new_evidence = []
        for proposed in request.evidence:
            item = EvidenceInput.model_validate(
                {
                    **proposed.model_dump(),
                    "subject_ids": tuple(dict.fromkeys((artifact_id, *proposed.subject_ids))),
                }
            )
            evidence_id = stable_id("evd", request.scope.key, proposed.model_dump(mode="json"))
            existing = await runtime.store.get(Evidence, request.scope, evidence_id)
            new_evidence.append(
                existing or Evidence.from_input(evidence_id, request.scope, item, now)
            )
        for evidence_id in request.evidence_ids:
            if await runtime.store.get(Evidence, request.scope, evidence_id) is None:
                raise NotFoundError("referenced evidence not found")
        evidence_ids = tuple(
            dict.fromkeys((*request.evidence_ids, *(record.id for record in new_evidence)))
        )
        actor = request.principal or request.provenance.source_id
        if (existing_artifact := await self._ledger.get(request.scope, artifact_id)) is not None:
            return await self._repeated(existing_artifact, request, evidence_ids, actor)
        await runtime.store.commit([Store.insert(record) for record in new_evidence])
        evidence = await self._assessor.evidence(
            request.scope, artifact_id=artifact_id, pattern_refs=(), evidence_ids=evidence_ids
        )
        check = self._assessor.check(
            evidence,
            knowledge_type=request.knowledge_type,
            scope=request.scope,
            risk=request.risk,
            volatility=request.volatility,
        )
        candidate = KnowledgeCandidate(
            id=stable_id("cand", artifact_id),
            scope=request.scope,
            claim=request.claim,
            knowledge_type=request.knowledge_type,
            representation=request.representation,
            explanation=request.explanation,
            conditions=request.conditions,
            source_experience_ids=request.experience_ids,
            source_pattern_ids=(),
            evidence_ids=evidence_ids,
            method=(
                SynthesisMethod.HUMAN_AUTHORED
                if request.provenance.origin is ProvenanceOrigin.HUMAN_AUTHORED
                else SynthesisMethod.SYSTEM_AUTHORED
            ),
            assessment=check.assessment,
            confidence=check.confidence,
            provenance=request.provenance,
            state=CandidateState.ACCEPTED,
            artifact_id=artifact_id,
            risk=request.risk,
            volatility=request.volatility,
            created_at=now,
        )
        artifact = KnowledgeArtifact(
            id=artifact_id,
            scope=request.scope,
            version=1,
            status=KnowledgeStatus.CANDIDATE,
            status_reason="proposed",
            knowledge_type=request.knowledge_type,
            category=request.category,
            subject=request.subject,
            claim=request.claim,
            representation=request.representation,
            explanation=request.explanation,
            conditions=request.conditions,
            dependencies=request.dependencies,
            candidate_id=candidate.id,
            source_pattern_ids=(),
            source_experience_ids=request.experience_ids,
            evidence_ids=evidence_ids,
            evidence=check.assessment,
            confidence=check.confidence,
            risk=request.risk,
            volatility=request.volatility,
            temporal=TemporalValidity(
                valid_from=request.valid_from,
                valid_until=request.valid_until,
                recorded_at=now,
                expires_at=request.expires_at,
            ),
            policy=check.policy.name,
            provenance=request.provenance,
            changed_by=actor,
            created_at=now,
        )
        try:
            return await self._enter_governance(artifact, check, candidate, actor)
        except ConflictError:
            # A concurrent identical proposal won; anything else is a different proposal.
            winner = await self._ledger.require(request.scope, artifact_id)
            return await self._repeated(winner, request, evidence_ids, actor)

    async def _repeated(
        self,
        existing: KnowledgeArtifact,
        request: ProposeKnowledgeRequest,
        evidence_ids: tuple[str, ...],
        actor: str,
    ) -> KnowledgeArtifact:
        """Return the knowledge an identical earlier proposal created, resuming it if needed."""
        first = await self._ledger.version(existing.scope, existing.id, 1)
        proposed = (
            request.knowledge_type,
            request.category,
            request.explanation,
            request.representation,
            request.conditions,
            request.dependencies,
            evidence_ids,
            request.experience_ids,
            request.risk,
            request.volatility,
            request.valid_from,
            request.valid_until,
            request.expires_at,
            request.provenance,
        )
        if first is None or fingerprint(to_jsonable_python(proposed)) != fingerprint(
            to_jsonable_python(
                (
                    first.knowledge_type,
                    first.category,
                    first.explanation,
                    first.representation,
                    first.conditions,
                    first.dependencies,
                    first.evidence_ids,
                    first.source_experience_ids,
                    first.risk,
                    first.volatility,
                    first.temporal.valid_from,
                    first.temporal.valid_until,
                    first.temporal.expires_at,
                    first.provenance,
                )
            )
        ):
            raise InvalidRequestError(
                "this claim has already been proposed; reassess or supersede it instead"
            )
        if existing.status is KnowledgeStatus.CANDIDATE:
            return await self._resume(existing, actor)
        return existing

    async def candidates(self, request: ListCandidatesRequest) -> tuple[KnowledgeCandidate, ...]:
        """Return knowledge candidates, newest first."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "learning.candidates"
        )
        items = [
            candidate
            for candidate in await self._runtime.store.find(KnowledgeCandidate, request.scope)
            if not request.states or candidate.state in request.states
        ]
        items.sort(key=lambda candidate: (candidate.created_at, candidate.id), reverse=True)
        return tuple(items[: request.limit])

    async def resynthesize(
        self, scope: Scope, artifact_ids: Iterable[str], actor: str
    ) -> frozenset[str]:
        """Revise knowledge whose source pattern a deletion revised; return the revised ids.

        The claim, evidence and confidence are rebuilt from the surviving
        pattern version with deterministic wording, so the review sees what
        the remaining experiences support. Knowledge whose pattern is no
        longer eligible for synthesis is left for reassessment.
        """
        store = self._runtime.store
        revised: set[str] = set()
        for artifact_id in sorted(set(artifact_ids)):
            artifact = await self._ledger.require(scope, artifact_id)
            if artifact.status.is_terminal or len(artifact.source_pattern_ids) != 1:
                continue
            pattern_id = artifact.source_pattern_ids[0].split("@")[0]
            pattern = await store.get(Pattern, scope, pattern_id)
            if (
                pattern is None
                or pattern.status is not PatternStatus.ELIGIBLE_FOR_SYNTHESIS
                or pattern.version_id in artifact.source_pattern_ids
            ):
                continue
            wording = await self._wording(pattern, enabled=False)
            revised.add(await self._revise(artifact, pattern, wording, actor))
        return frozenset(revised)

    async def _require_pattern(self, scope: Scope, pattern_id: str) -> None:
        pattern = await self._runtime.store.get(Pattern, scope, pattern_id)
        if pattern is None:
            raise NotFoundError("pattern not found")
        raise InvalidRequestError(
            f"pattern {pattern_id} is {pattern.status.value}, not eligible for synthesis"
        )

    async def _wording(self, pattern: Pattern, *, enabled: bool) -> DraftedClaim:
        if not enabled or self._assistant is None:
            return DraftedClaim(claim=pattern.claim)
        drafted = await self._assistant.draft_claim(pattern)
        if drafted.rejected is not None:
            await self._runtime.store.commit(
                [
                    self._runtime.audit(
                        pattern.scope,
                        subject_kind="pattern",
                        subject_id=pattern.id,
                        action="knowledge.wording_rejected",
                        actor="learnweave-synthesis",
                        reason=drafted.rejected.validation_detail,
                        details={
                            "pattern_version": pattern.version,
                            "model": drafted.rejected.model,
                            "task": drafted.rejected.task,
                            "template_version": drafted.rejected.template_version,
                        },
                    )
                ]
            )
        return drafted

    async def _create(
        self,
        pattern: Pattern,
        wording: DraftedClaim,
        actor: str,
        *,
        supersedes: KnowledgeArtifact | None,
    ) -> str:
        assert pattern.knowledge_type is not None
        claim, model = wording.claim, wording.model
        scope = pattern.scope
        now = self._runtime.clock()
        artifact_id = (
            stable_id("kn", scope.key, pattern.id)
            if supersedes is None
            else stable_id("kn", scope.key, pattern.id, pattern.version)
        )
        evidence = await self._assessor.evidence(
            scope,
            artifact_id=artifact_id,
            pattern_refs=(pattern.version_id,),
            evidence_ids=pattern.evidence_ids,
        )
        check = self._assessor.check(
            evidence,
            knowledge_type=pattern.knowledge_type,
            scope=scope,
            risk=pattern.risk,
            volatility=pattern.volatility,
        )
        contradicts = await self._contradictions(pattern, artifact_id)
        provenance = Provenance(
            source_id="learnweave-synthesis",
            source_kind=SourceKind.LEARNWEAVE,
            derived_from=(pattern.version_id,),
        )
        candidate = KnowledgeCandidate(
            id=stable_id("cand", artifact_id, pattern.version_id),
            scope=scope,
            claim=claim,
            knowledge_type=pattern.knowledge_type,
            representation=pattern.representation,
            explanation=pattern.explanation,
            conditions=pattern.conditions,
            source_experience_ids=pattern.experience_ids,
            source_pattern_ids=(pattern.version_id,),
            evidence_ids=pattern.evidence_ids,
            method=_method(pattern, model),
            assessment=check.assessment,
            confidence=check.confidence,
            contradictions=contradicts,
            provenance=provenance,
            model=model,
            rejected_model=wording.rejected,
            state=CandidateState.ACCEPTED,
            artifact_id=artifact_id,
            risk=pattern.risk,
            volatility=pattern.volatility,
            created_at=now,
        )
        artifact = KnowledgeArtifact(
            id=artifact_id,
            scope=scope,
            version=1,
            status=KnowledgeStatus.CANDIDATE,
            status_reason="synthesized from an eligible pattern",
            knowledge_type=pattern.knowledge_type,
            category=pattern.type.value,
            subject=pattern.subject,
            claim=claim,
            representation=pattern.representation,
            explanation=pattern.explanation,
            conditions=pattern.conditions,
            candidate_id=candidate.id,
            source_pattern_ids=(pattern.version_id,),
            source_experience_ids=pattern.experience_ids,
            evidence_ids=pattern.evidence_ids,
            evidence=check.assessment,
            confidence=check.confidence,
            risk=pattern.risk,
            volatility=pattern.volatility,
            temporal=TemporalValidity(recorded_at=now),
            policy=check.policy.name,
            provenance=provenance,
            model=model,
            contradicts=contradicts,
            supersedes=None if supersedes is None else supersedes.id,
            changed_by=actor,
            created_at=now,
        )
        await self._enter_governance(artifact, check, candidate, actor)
        return artifact_id

    async def _enter_governance(
        self,
        artifact: KnowledgeArtifact,
        check: PolicyCheck,
        candidate: KnowledgeCandidate,
        actor: str,
    ) -> KnowledgeArtifact:
        """Commit proposal, assessment, routing and any activation as one transaction."""
        transitions = (
            Transition(artifact, "knowledge.proposed"),
            *self._routing(artifact, check),
        )
        (stored,) = await self._ledger.commit(
            [Chain(None, transitions)], actor=actor, extra=[Store.insert(candidate)]
        )
        return stored[-1]

    async def _resume(self, artifact: KnowledgeArtifact, actor: str) -> KnowledgeArtifact:
        """Finish governance entry of a candidate against current evidence and policy."""
        check = await self._assessor.check_artifact(artifact)
        base = artifact.evolve(
            evidence=check.assessment, confidence=check.confidence, policy=check.policy.name
        )
        (stored,) = await self._ledger.commit(
            [Chain(artifact, self._routing(base, check))], actor=actor
        )
        return stored[-1]

    def _routing(self, artifact: KnowledgeArtifact, check: PolicyCheck) -> tuple[Transition, ...]:
        """Return the transitions from candidate through assessment to the routed status."""
        status, reason = routed_status(check)
        assessed = artifact.evolve(
            status=KnowledgeStatus.ASSESSED,
            status_reason=reason
            if status is KnowledgeStatus.ASSESSED
            else "evidence assessed against policy",
        )
        transitions = [Transition(assessed, "knowledge.assessed", reason)]
        if status is KnowledgeStatus.ASSESSED:
            return tuple(transitions)
        routed = assessed.evolve(status=status, status_reason=reason)
        transitions.append(Transition(routed, f"knowledge.{status.value}", reason))
        if status is KnowledgeStatus.VALIDATED and check.policy.auto_activate:
            reason = f"activated automatically by policy {check.policy.name}"
            transitions.append(
                Transition(
                    routed.evolve(
                        status=KnowledgeStatus.ACTIVE,
                        status_reason=reason,
                        temporal=self._validated(routed),
                    ),
                    "knowledge.activated",
                    reason,
                )
            )
        return tuple(transitions)

    def _validated(self, artifact: KnowledgeArtifact) -> TemporalValidity:
        from learnweave.temporal.assessment import schedule

        return schedule(self._runtime.config.temporal, artifact, now=self._runtime.clock())

    async def _revise(
        self,
        current: KnowledgeArtifact,
        pattern: Pattern,
        wording: DraftedClaim,
        actor: str,
    ) -> str:
        """Create a new version from a newer pattern version; a new version is not presumed better."""
        claim, model = wording.claim, wording.model
        evidence = await self._assessor.evidence(
            current.scope,
            artifact_id=current.id,
            pattern_refs=(pattern.version_id,),
            evidence_ids=pattern.evidence_ids,
        )
        check = self._assessor.check(
            evidence,
            knowledge_type=current.knowledge_type,
            scope=current.scope,
            risk=pattern.risk,
            volatility=pattern.volatility,
        )
        revised = current.evolve(
            claim=claim,
            representation=pattern.representation,
            explanation=pattern.explanation,
            conditions=pattern.conditions,
            source_pattern_ids=(pattern.version_id,),
            source_experience_ids=pattern.experience_ids,
            evidence_ids=pattern.evidence_ids,
            evidence=check.assessment,
            confidence=check.confidence,
            risk=pattern.risk,
            volatility=pattern.volatility,
            policy=check.policy.name,
            model=model,
        )
        status, reason = revised_status(
            current, revised, check, source="revised from a newer pattern version"
        )
        await self._ledger.write(
            revised.evolve(status=status, status_reason=reason),
            current,
            action="knowledge.revised",
            actor=actor,
            reason=reason,
        )
        return current.id

    async def _contradictions(self, pattern: Pattern, artifact_id: str) -> tuple[str, ...]:
        polarity = _polarity(pattern.representation)
        if polarity is None:
            return ()
        found = []
        for artifact in await self._ledger.find(
            pattern.scope, field="subject", value=pattern.subject
        ):
            other = _polarity(artifact.representation)
            if (
                artifact.id != artifact_id
                and not artifact.status.is_terminal
                and other is not None
                and other != polarity
                and artifact.representation.get("steps") == pattern.representation.get("steps")
            ):
                found.append(artifact.id)
        return tuple(found)


def _polarity(representation: Payload) -> str | None:
    for key in _POLARITY_KEYS:
        value = representation.get(key)
        if value in {"success", "failure"}:
            return str(value)
    return None


def _method(pattern: Pattern, model: ModelProvenance | None) -> SynthesisMethod:
    method = _METHODS.get(pattern.type, SynthesisMethod.STATISTICAL_ANALYSIS)
    return SynthesisMethod.HYBRID if model is not None else method

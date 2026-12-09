"""Experience ingestion, correction, observation and outcome management."""

from __future__ import annotations

from typing import TYPE_CHECKING

from learnweave.core.models import Scope, fingerprint, new_id, stable_id
from learnweave.core.runtime import Action
from learnweave.errors import InvalidRequestError, NotFoundError
from learnweave.experiences.models import (
    DeletedExperience,
    Experience,
    ExperienceInput,
    ExperienceView,
    Observation,
    ObservationBasis,
    ObservationInput,
    Outcome,
    OutcomeInput,
    VerificationStatus,
    deletion_actor,
)
from learnweave.experiences.requests import (
    CorrectExperienceRequest,
    DeleteExperiencesRequest,
    DeletionImpact,
    ExperienceInterpretation,
    GetExperienceRequest,
    IngestedExperience,
    IngestExperiencesRequest,
    IngestExperiencesResult,
    IngestStatus,
    InterpretExperienceRequest,
    ListExperiencesRequest,
    RecordObservationRequest,
    RecordOutcomeRequest,
    VerifyObservationRequest,
)
from learnweave.repositories.base import Operation, Store

if TYPE_CHECKING:
    import builtins
    from datetime import datetime

    from learnweave.core.models import Provenance
    from learnweave.core.runtime import Runtime
    from learnweave.integrations.assistant import ModelAssistant
    from learnweave.temporal.retention import RetentionService


class ExperienceService:
    """Experience Management domain."""

    def __init__(
        self,
        runtime: Runtime,
        assistant: ModelAssistant | None,
        impact: RetentionService,
    ) -> None:
        self._runtime = runtime
        self._store = runtime.store
        self._assistant = assistant
        self._impact = impact

    async def ingest(self, request: IngestExperiencesRequest) -> IngestExperiencesResult:
        """Ingest experiences idempotently.

        Re-submitting an experience with the same source and external id, or
        identical content, returns ``duplicate``. Different content under the
        same external id returns ``conflict`` and is not stored.

        Raises:
            InvalidRequestError: The batch exceeds the configured limit.
        """
        runtime = self._runtime
        await runtime.authorize(
            request.principal, request.scope, Action.WRITE, "experiences.ingest"
        )
        if len(request.experiences) > runtime.config.limits.max_batch_size:
            raise InvalidRequestError("the batch exceeds limits.max_batch_size")
        items: list[IngestedExperience] = []
        operations: list[Operation] = []
        seen: dict[str, str] = {}
        for position, item in enumerate(request.experiences):
            experience_id, digest = _identity(request.scope, item)
            existing = await self._store.get(Experience, request.scope, experience_id)
            known = existing.content_digest if existing else seen.get(experience_id)
            if known is not None:
                status = IngestStatus.DUPLICATE if known == digest else IngestStatus.CONFLICT
                items.append(
                    IngestedExperience(
                        position=position, experience_id=experience_id, status=status
                    )
                )
                continue
            seen[experience_id] = digest
            operations.extend(self._build(request.scope, experience_id, digest, item))
            items.append(
                IngestedExperience(
                    position=position, experience_id=experience_id, status=IngestStatus.CREATED
                )
            )
        await self._store.commit(operations)
        for item in items:
            if item.status is IngestStatus.CREATED:
                await runtime.emit("experience.ingested", request.scope, item.experience_id)
        return IngestExperiencesResult(items=tuple(items))

    def _build(
        self,
        scope: Scope,
        experience_id: str,
        digest: str,
        item: ExperienceInput,
        *,
        corrects: str | None = None,
        reason: str | None = None,
    ) -> builtins.list[Operation]:
        now = self._runtime.clock()
        observations = [
            self._observation(
                scope, experience_id, f"{experience_id}:obs:{index}", source, item.provenance, now
            )
            for index, source in enumerate(item.observations)
        ]
        outcome = (
            None
            if item.outcome is None
            else self._outcome(
                scope, experience_id, f"{experience_id}:out:0", item.outcome, item.provenance, now
            )
        )
        experience = Experience(
            id=experience_id,
            scope=scope,
            type=item.type,
            categories=item.categories,
            description=item.description,
            payload=item.payload,
            occurred_at=item.occurred_at,
            recorded_at=now,
            context=item.context,
            provenance=item.provenance,
            external_id=item.external_id,
            actor_ref=item.actor_ref,
            execution_ref=item.execution_ref,
            steps=item.steps,
            metadata=item.metadata,
            content_digest=digest,
            observation_refs=tuple(observation.id for observation in observations),
            outcome_ref=None if outcome is None else outcome.id,
            corrects=corrects,
            correction_reason=reason,
        )
        operations: list[Operation] = [Store.insert(experience)]
        operations.extend(Store.insert(observation) for observation in observations)
        if outcome is not None:
            operations.append(Store.insert(outcome))
        return operations

    @staticmethod
    def _observation(
        scope: Scope,
        experience_id: str,
        observation_id: str,
        source: ObservationInput,
        default: Provenance,
        now: datetime,
    ) -> Observation:
        return Observation(
            id=observation_id,
            scope=scope,
            experience_id=experience_id,
            category=source.category,
            basis=source.basis,
            description=source.description,
            values=source.values,
            verification=source.verification,
            provenance=source.provenance or default,
            recorded_at=now,
        )

    @staticmethod
    def _outcome(
        scope: Scope,
        experience_id: str,
        outcome_id: str,
        source: OutcomeInput,
        default: Provenance,
        now: datetime,
        *,
        supersedes: str | None = None,
        reason: str | None = None,
    ) -> Outcome:
        return Outcome(
            id=outcome_id,
            scope=scope,
            experience_id=experience_id,
            status=source.status,
            evaluator=source.evaluator,
            method=source.method,
            metrics=source.metrics,
            summary=source.summary,
            provenance=source.provenance or default,
            recorded_at=now,
            supersedes=supersedes,
            reason=reason,
        )

    async def correct(self, request: CorrectExperienceRequest) -> ExperienceView:
        """Record a correcting experience; the original stays unchanged.

        Raises:
            NotFoundError: The experience does not exist in the scope.
            InvalidRequestError: The experience was already corrected.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.WRITE, "experiences.correct"
        )
        original = await self._require(request.scope, request.experience_id)
        if await self._store.find(
            Experience, request.scope, field="corrects", value=original.id, limit=1
        ):
            raise InvalidRequestError(
                "the experience was already corrected; correct the newest version"
            )
        digest = fingerprint([request.replacement.model_dump(mode="json"), original.id])
        experience_id = stable_id("exp", request.scope.key, "correction", original.id, digest)
        operations = self._build(
            request.scope,
            experience_id,
            digest,
            request.replacement,
            corrects=original.id,
            reason=request.reason,
        )
        operations.append(
            self._runtime.audit(
                request.scope,
                subject_kind=Experience.KIND,
                subject_id=original.id,
                action="experience.corrected",
                actor=request.principal or request.replacement.provenance.source_id,
                reason=request.reason,
                details={"correction_id": experience_id},
            )
        )
        await self._store.commit(operations)
        await self._runtime.emit(
            "experience.corrected", request.scope, original.id, correction_id=experience_id
        )
        return await self.get(
            GetExperienceRequest(
                scope=request.scope, experience_id=experience_id, principal=request.principal
            )
        )

    async def record_observation(self, request: RecordObservationRequest) -> Observation:
        """Add an observation to an experience.

        Raises:
            NotFoundError: The experience does not exist in the scope.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.WRITE, "experiences.record_observation"
        )
        experience = await self._require(request.scope, request.experience_id)
        observation = self._observation(
            request.scope,
            experience.id,
            new_id("obs"),
            request.observation,
            experience.provenance,
            self._runtime.clock(),
        )
        await self._store.commit([Store.insert(observation)])
        return observation

    async def verify_observation(self, request: VerifyObservationRequest) -> Observation:
        """Record a verification decision as a superseding observation.

        Raises:
            NotFoundError: The observation does not exist in the scope.
            InvalidRequestError: The observation was already superseded, or an
                inferred observation would become verified without direct evidence.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.WRITE, "experiences.verify_observation"
        )
        current = await self._store.get(Observation, request.scope, request.observation_id)
        if current is None:
            raise NotFoundError("observation not found")
        if await self._store.find(
            Observation, request.scope, field="supersedes", value=current.id, limit=1
        ):
            raise InvalidRequestError("the observation was already superseded")
        updated = current.evolve(
            id=new_id("obs"),
            verification=request.verification,
            supersedes=current.id,
            reason=request.reason,
            recorded_at=self._runtime.clock(),
            basis=(
                ObservationBasis.DERIVED
                if current.basis is ObservationBasis.INFERRED
                and request.verification is VerificationStatus.VERIFIED
                else current.basis
            ),
        )
        audit = self._runtime.audit(
            request.scope,
            subject_kind=Observation.KIND,
            subject_id=current.id,
            action=f"observation.{request.verification.value}",
            actor=request.verifier.source_id,
            reason=request.reason,
            details={
                "replacement_id": updated.id,
                "verifier_kind": request.verifier.source_kind.value,
            },
        )
        await self._store.commit([Store.insert(updated), audit])
        return updated

    async def record_outcome(self, request: RecordOutcomeRequest) -> Outcome:
        """Record or correct the canonical outcome of an experience.

        Raises:
            NotFoundError: The experience or superseded outcome does not exist.
            InvalidRequestError: A canonical outcome exists and ``supersedes``
                does not name it.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.WRITE, "experiences.record_outcome"
        )
        experience = await self._require(request.scope, request.experience_id)
        canonical = _current(
            await self._store.find(Outcome, request.scope, field="experience", value=experience.id)
        )
        current_id = None if canonical is None else canonical[0].id
        if request.supersedes != current_id:
            raise InvalidRequestError(
                "an outcome correction must supersede the canonical outcome"
                if current_id is not None
                else "the experience has no outcome to supersede"
            )
        outcome = self._outcome(
            request.scope,
            experience.id,
            new_id("out"),
            request.outcome,
            experience.provenance,
            self._runtime.clock(),
            supersedes=request.supersedes,
            reason=request.reason,
        )
        operations: list[Operation] = [Store.insert(outcome)]
        if current_id is not None:
            operations.append(
                self._runtime.audit(
                    request.scope,
                    subject_kind=Outcome.KIND,
                    subject_id=current_id,
                    action="outcome.corrected",
                    actor=request.principal or request.outcome.evaluator,
                    reason=request.reason,
                    details={"replacement_id": outcome.id},
                )
            )
        await self._store.commit(operations)
        return outcome

    async def get(self, request: GetExperienceRequest) -> ExperienceView:
        """Return an experience with its current observations and outcome.

        Raises:
            NotFoundError: The experience does not exist in the scope.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "experiences.get"
        )
        experience = await self._require(request.scope, request.experience_id)
        observations = await self._store.find(
            Observation, request.scope, field="experience", value=experience.id
        )
        outcomes = await self._store.find(
            Outcome, request.scope, field="experience", value=experience.id
        )
        corrections = await self._store.find(
            Experience, request.scope, field="corrects", value=experience.id, limit=1
        )
        return ExperienceView(
            experience=experience,
            observations=_current_all(observations),
            outcome=None if (canonical := _current(outcomes)) is None else canonical[0],
            corrected_by=corrections[0].id if corrections else None,
        )

    async def list(self, request: ListExperiencesRequest) -> tuple[ExperienceView, ...]:
        """Return experiences matching the request, newest first."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "experiences.list"
        )
        views = await self.load(request.scope, include_corrected=request.include_corrected)
        selected = [
            view
            for view in views
            if (not request.types or view.experience.type in request.types)
            and (request.category is None or request.category in view.experience.categories)
            and (request.since is None or view.experience.occurred_at >= request.since)
            and (request.until is None or view.experience.occurred_at < request.until)
        ]
        selected.sort(key=lambda view: view.experience.occurred_at, reverse=True)
        return tuple(selected[: request.limit])

    async def load(
        self,
        scope: Scope,
        *,
        include_corrected: bool = False,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> builtins.list[ExperienceView]:
        """Return experience views of a scope, oldest first, within the run limit."""
        limit = self._runtime.config.limits.max_records_per_run
        experiences = await self._store.find(Experience, scope)
        observations = await self._store.find(Observation, scope)
        outcomes = await self._store.find(Outcome, scope)
        corrected_by = {item.corrects: item.id for item in experiences if item.corrects is not None}
        by_experience_obs: dict[str, list[Observation]] = {}
        for observation in observations:
            by_experience_obs.setdefault(observation.experience_id, []).append(observation)
        by_experience_out: dict[str, list[Outcome]] = {}
        for outcome in outcomes:
            by_experience_out.setdefault(outcome.experience_id, []).append(outcome)
        views = []
        for experience in experiences:
            if (since is not None and experience.occurred_at < since) or (
                until is not None and experience.occurred_at >= until
            ):
                continue
            correction = corrected_by.get(experience.id)
            if correction is not None and not include_corrected:
                continue
            canonical = _current(by_experience_out.get(experience.id, []))
            views.append(
                ExperienceView(
                    experience=experience,
                    observations=_current_all(by_experience_obs.get(experience.id, [])),
                    outcome=None if canonical is None else canonical[0],
                    corrected_by=correction,
                )
            )
        views.sort(key=lambda view: (view.experience.occurred_at, view.experience.id))
        return views[-limit:]

    async def interpret(self, request: InterpretExperienceRequest) -> ExperienceInterpretation:
        """Draft a structured experience from unstructured text.

        Uses the configured model when available and falls back to a
        deterministic draft otherwise. The draft is never ingested
        automatically, and every extracted observation is unverified.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.WRITE, "experiences.interpret"
        )
        from learnweave.integrations.assistant import deterministic_interpretation

        if self._assistant is None:
            return deterministic_interpretation(request, "no model provider is configured")
        return await self._assistant.interpret_experience(request)

    async def delete(self, request: DeleteExperiencesRequest) -> DeletionImpact:
        """Delete experiences with their observations and outcomes.

        In one transaction the experiences are deleted, a content-free
        tombstone records each deletion, and every pattern that referenced a
        deleted experience is recomputed from the surviving experiences or
        retired. Knowledge derived from them is then withdrawn for review.
        Repeating the request is safe: it completes a reassessment that an
        earlier failure interrupted and otherwise changes nothing. Each newly
        deleted experience then publishes a content-free ``experience.deleted``
        event, so copies outside LearnWeave can be erased by identifier.
        """
        runtime = self._runtime
        scope = request.scope
        await runtime.authorize(request.principal, scope, Action.DELETE, "experiences.delete")
        actor = deletion_actor(request.principal)
        reason = request.reason.value
        deleted: list[str] = []
        missing: list[str] = []
        already: list[str] = []
        pending: list[tuple[DeletedExperience, int]] = []
        revisions: dict[str, int] = {}
        operations: list[Operation] = []
        for experience_id in sorted(request.experience_ids):
            experience = await self._store.get(Experience, scope, experience_id)
            tombstone = await self._store.get_with_revision(DeletedExperience, scope, experience_id)
            if experience is None:
                if tombstone is None:
                    missing.append(experience_id)
                    continue
                already.append(experience_id)
                if not tombstone[0].resolved:
                    pending.append(tombstone)
                continue
            deleted.append(experience_id)
            revisions[experience_id] = 0 if tombstone is None else tombstone[1]
            operations.append(Store.delete(Experience, scope, experience_id))
            observations = await self._store.find(
                Observation, scope, field="experience", value=experience_id
            )
            outcomes = await self._store.find(
                Outcome, scope, field="experience", value=experience_id
            )
            operations.extend(Store.delete(Observation, scope, item.id) for item in observations)
            operations.extend(Store.delete(Outcome, scope, item.id) for item in outcomes)
            operations.append(
                runtime.audit(
                    scope,
                    subject_kind=Experience.KIND,
                    subject_id=experience_id,
                    action="experience.deleted",
                    actor=actor,
                    reason=reason,
                )
            )
        revised: tuple[str, ...] = ()
        retired: tuple[str, ...] = ()
        if deleted:
            gone = frozenset(deleted)
            survivors = [
                view
                for view in await self.load(scope, include_corrected=True)
                if view.experience.id not in gone
                and (view.corrected_by is None or view.corrected_by in gone)
            ]
            plan = await self._impact.plan(scope, gone, survivors, actor=actor, reason=reason)
            operations.extend(plan.operations)
            revised, retired = plan.revised, plan.retired
            now = runtime.clock()
            for experience_id in deleted:
                tombstone = DeletedExperience(
                    id=experience_id,
                    scope=scope,
                    deleted_at=now,
                    reason=request.reason,
                    actor=actor,
                    affected_patterns=plan.patterns[experience_id],
                    affected_artifacts=plan.artifacts,
                )
                operations.append(Store.put(tombstone, expected_revision=revisions[experience_id]))
                pending.append((tombstone, revisions[experience_id] + 1))
        await self._store.commit(operations)
        artifacts = sorted(
            {ref for tombstone, _ in pending for ref in tombstone.affected_artifacts}
        )
        await self._impact.reassess(scope, artifacts, reason)
        await self._store.commit(
            [
                Store.put(tombstone.evolve(resolved=True), expected_revision=revision)
                for tombstone, revision in pending
            ]
        )
        patterns = {ref for tombstone, _ in pending for ref in tombstone.affected_patterns}
        for experience_id in deleted:
            # Content-free, so downstream copies can be erased by identifier.
            await runtime.emit("experience.deleted", scope, experience_id, reason=reason)
        return DeletionImpact(
            deleted=tuple(deleted),
            not_found=tuple(missing),
            already_deleted=tuple(already),
            affected_patterns=tuple(sorted(patterns)),
            revised_patterns=revised,
            retired_patterns=retired,
            affected_artifacts=tuple(artifacts),
        )

    async def _require(self, scope: Scope, experience_id: str) -> Experience:
        experience = await self._store.get(Experience, scope, experience_id)
        if experience is None:
            raise NotFoundError("experience not found")
        return experience


def _identity(scope: Scope, item: ExperienceInput) -> tuple[str, str]:
    digest = fingerprint(item.model_dump(mode="json"))
    if item.external_id is not None:
        return stable_id("exp", scope.key, item.provenance.source_id, item.external_id), digest
    return stable_id("exp", scope.key, digest), digest


def _current_all[R: Observation | Outcome](records: list[R]) -> tuple[R, ...]:
    superseded = {record.supersedes for record in records if record.supersedes is not None}
    return tuple(
        sorted((r for r in records if r.id not in superseded), key=lambda r: (r.recorded_at, r.id))
    )


def _current[R: Observation | Outcome](records: list[R]) -> tuple[R] | None:
    current = _current_all(records)
    return None if not current else (current[-1],)

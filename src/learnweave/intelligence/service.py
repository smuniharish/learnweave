"""Pattern discovery, analysis and lifecycle."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from pydantic import AwareDatetime, Field

from learnweave.core.models import (
    CollectionMethod,
    FrozenModel,
    Identifier,
    ModelProvenance,
    Provenance,
    Request,
    Scope,
    SourceKind,
    Text,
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
from learnweave.evidence.models import (
    ANALYSIS_SOURCE,
    Evidence,
    EvidenceRelation,
    EvidenceType,
    Statistic,
    analysis_evidence_id,
)
from learnweave.experiences.models import VerificationStatus
from learnweave.intelligence.detectors import DEFAULT_DETECTORS, DetectionContext
from learnweave.intelligence.models import (
    MAX_REFERENCES,
    MembershipRole,
    Pattern,
    PatternDraft,
    PatternMembership,
    PatternStatus,
    PatternType,
    PatternVersion,
)
from learnweave.repositories.base import Operation, Store

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from learnweave.core.runtime import Runtime
    from learnweave.experiences.models import ExperienceView
    from learnweave.experiences.service import ExperienceService
    from learnweave.integrations.assistant import ModelAssistant
    from learnweave.intelligence.detectors import PatternDetector

_TERMINAL = frozenset({PatternStatus.RETIRED, PatternStatus.SUPERSEDED})
_PENDING = PatternStatus.PENDING_REASSESSMENT
_WITHOUT_EVIDENCE = _TERMINAL | {_PENDING}
# Reads of the source history retried when a concurrent change invalidates one.
_SNAPSHOT_ATTEMPTS = 3
"""Statuses whose version records no analysis evidence: their support is not current."""


def _digest(draft: PatternDraft) -> str:
    """Return the content digest of a detected pattern, over its complete experience lists."""
    return fingerprint(draft.model_dump(mode="json"))


class DiscoverPatternsRequest(Request):
    """Run pattern discovery over current experiences.

    Attributes:
        scope: Scope to analyse.
        since: Only experiences that occurred at or after this time.
        until: Only experiences that occurred before this time.
        retire_missing: Retire patterns no longer detected. Only honoured for
            unbounded, complete analyses, where absence is meaningful.
    """

    scope: Scope
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    retire_missing: bool = True


class DiscoveryResult(FrozenModel):
    """Outcome of a discovery pass.

    Attributes:
        analysed_experiences: Experiences loaded for analysis.
        complete: Whether every experience in range was analysed; ``False``
            when ``max_records_per_run`` limited the population. No patterns
            are published or changed from an incomplete range.
        created: Newly detected patterns.
        updated: Patterns that received a new version.
        unchanged: Patterns detected again without change.
        retired: Patterns retired because they are no longer supported.
    """

    analysed_experiences: int
    complete: bool = True
    created: tuple[str, ...] = ()
    updated: tuple[str, ...] = ()
    unchanged: tuple[str, ...] = ()
    retired: tuple[str, ...] = ()

    @property
    def changed(self) -> tuple[str, ...]:
        """Return patterns that received a new version."""
        return self.created + self.updated + self.retired


class GetPatternRequest(Request):
    """Fetch a pattern, optionally at a specific version."""

    scope: Scope
    pattern_id: Identifier
    version: Annotated[int, Field(ge=1)] | None = None


class ListPatternsRequest(Request):
    """List patterns of a scope.

    Attributes:
        scope: Scope to list.
        statuses: Only these statuses; empty selects all.
        types: Only these types; empty selects all.
        limit: Most patterns returned.
    """

    scope: Scope
    statuses: frozenset[PatternStatus] = frozenset()
    types: frozenset[PatternType] = frozenset()
    limit: Annotated[int, Field(ge=1, le=10_000)] = 200


class PatternHistoryRequest(Request):
    """Fetch every version of a pattern."""

    scope: Scope
    pattern_id: Identifier


class RetirePatternRequest(Request):
    """Retire a pattern, or mark it superseded by another pattern.

    Attributes:
        scope: Scope of the pattern.
        pattern_id: Pattern to retire.
        reason: Justification.
        actor: Who retires it.
        superseded_by: Replacement pattern; marks the pattern superseded.
    """

    scope: Scope
    pattern_id: Identifier
    reason: Text
    actor: Identifier
    superseded_by: Identifier | None = None


class ExplainPatternRequest(Request):
    """Ask the model for a plain-language explanation of a pattern.

    The explanation is returned for people and is never treated as evidence.
    """

    scope: Scope
    pattern_id: Identifier


class PatternExplanation(FrozenModel):
    """Plain-language explanation of a pattern.

    Attributes:
        pattern_id: Explained pattern.
        explanation: Explanation text.
        caveats: Limitations a reader should consider.
        model: Model step details; ``None`` for the deterministic explanation.
        fallback_reason: Why the deterministic explanation was used.
    """

    pattern_id: str
    explanation: str
    caveats: tuple[str, ...] = ()
    model: ModelProvenance | None = None
    fallback_reason: str | None = None


class PatternWriter:
    """Detects, analyses and versions patterns; shared by discovery and deletion.

    It only builds operations. Callers commit them, so a pattern change can
    be atomic with the change that caused it.
    """

    def __init__(self, runtime: Runtime, detectors: Sequence[PatternDetector]) -> None:
        names = [detector.name for detector in detectors]
        if len(set(names)) != len(names):
            raise InvalidRequestError("pattern detector names must be unique")
        self._runtime = runtime
        self.detectors = tuple(detectors)

    def detect(
        self, scope: Scope, views: Sequence[ExperienceView]
    ) -> tuple[dict[str, PatternDraft], dict[str, str]]:
        """Run every detector; return drafts and detector names by pattern id."""
        runtime = self._runtime
        context = DetectionContext(
            views=views,
            config=runtime.config.detection,
            drift_threshold=runtime.config.temporal.drift_threshold,
        )
        drafts: dict[str, PatternDraft] = {}
        detected_by: dict[str, str] = {}
        for detector in self.detectors:
            for draft in detector.detect(context):
                pattern_id = stable_id("pat", scope.key, detector.name, *draft.signature)
                drafts[pattern_id] = draft
                detected_by[pattern_id] = detector.name
        return drafts, detected_by

    def version(
        self,
        scope: Scope,
        pattern_id: str,
        draft: PatternDraft,
        digest: str,
        current: Pattern | None,
    ) -> Pattern:
        """Return the next version of a pattern for ``draft``."""
        now = self._runtime.clock()
        status, reason = self._analyse(draft)
        version = 1 if current is None else current.version + 1
        evidence_id = analysis_evidence_id(pattern_id, version)
        content = {
            key: value
            for key, value in dict(draft).items()
            if key not in {"signature", "comparison_experience_ids"}
        }
        # Patterns present a bounded window; `PatternMembership` records hold every reference.
        content["experience_ids"] = draft.experience_ids[:MAX_REFERENCES]
        content["counter_experience_ids"] = draft.counter_experience_ids[:MAX_REFERENCES]
        return Pattern(
            id=pattern_id,
            scope=scope,
            version=version,
            status=status,
            status_reason=reason,
            **content,
            evidence_ids=(evidence_id,),
            content_digest=digest,
            detected_at=now if current is None else current.detected_at,
            updated_at=now,
            members_indexed=True,
            comparison_indexed=bool(draft.comparison_experience_ids),
        )

    async def revise(
        self,
        scope: Scope,
        pattern_id: str,
        draft: PatternDraft,
        current: Pattern | None,
        actor: str | None,
        action: str | None = None,
    ) -> tuple[Pattern, list[Operation]]:
        """Return the next version of a pattern for ``draft`` and the operations persisting it.

        The operations also bring the pattern's `PatternMembership` records in
        line with every experience of ``draft``, so they commit atomically with
        the version. ``action`` defaults to ``pattern.<status>``.
        """
        pattern = self.version(scope, pattern_id, draft, _digest(draft), current)
        operations = self.write(
            pattern, current, actor, action or f"pattern.{pattern.status.value}"
        )
        operations.extend(await self._memberships(scope, pattern_id, draft, current))
        return pattern, operations

    async def _memberships(
        self, scope: Scope, pattern_id: str, draft: PatternDraft, current: Pattern | None
    ) -> list[Operation]:
        wanted = {
            record.id: record
            for role, refs in (
                (MembershipRole.SUPPORTING, draft.experience_ids),
                (MembershipRole.CONTRADICTING, draft.counter_experience_ids),
                (MembershipRole.COMPARISON, draft.comparison_experience_ids),
            )
            for record in (PatternMembership.of(scope, pattern_id, ref, role) for ref in refs)
        }
        stored: set[str] = set()
        if current is not None and current.members_indexed:
            stored = {
                record.id
                for record in await self._runtime.store.find(
                    PatternMembership, scope, field="pattern", value=pattern_id
                )
            }
        operations: list[Operation] = [
            Store.delete(PatternMembership, scope, record_id)
            for record_id in sorted(stored - wanted.keys())
        ]
        operations.extend(Store.insert(wanted[key]) for key in sorted(wanted.keys() - stored))
        return operations

    async def dependents(
        self, scope: Scope, experience_ids: Iterable[str]
    ) -> dict[str, tuple[Pattern, ...]]:
        """Return, for each experience, every pattern that may depend on it.

        Memberships find every pattern versioned since membership tracking,
        whatever the position of the experience in its history. A pattern
        stored before then is found through its own references, which are
        complete unless they were truncated; a truncated one is returned for
        every experience, and its reassessment rebuilds its membership.
        """
        store = self._runtime.store
        ids = sorted(set(experience_ids))
        linked: dict[str, set[str]] = {ref: set() for ref in ids}
        for membership in await store.find_any(
            PatternMembership, scope, field="experience", values=ids
        ):
            linked[membership.experience_id].add(membership.pattern_id)
        every = {pattern.id: pattern for pattern in await store.find(Pattern, scope)}
        legacy: set[str] = set()
        for pattern in every.values():
            if pattern.membership_incomplete:
                legacy.add(pattern.id)
            elif not pattern.members_indexed:
                for ref in {
                    *pattern.experience_ids,
                    *pattern.counter_experience_ids,
                } & linked.keys():
                    linked[ref].add(pattern.id)
        return {
            ref: tuple(every[key] for key in sorted((linked[ref] | legacy) & every.keys()))
            for ref in ids
        }

    def ended(self, current: Pattern, status: PatternStatus, reason: str) -> Pattern:
        """Return the next version of ``current`` with a new status and unchanged content.

        Used to retire, supersede or suspend a pattern pending reassessment.
        """
        return current.evolve(
            version=current.version + 1,
            status=status,
            status_reason=reason,
            updated_at=self._runtime.clock(),
        )

    def _analyse(self, draft: PatternDraft) -> tuple[PatternStatus, str]:
        config = self._runtime.config.detection
        support = draft.support
        eligible = draft.knowledge_type is not None
        if draft.critical:
            if eligible:
                return (
                    PatternStatus.ELIGIBLE_FOR_SYNTHESIS,
                    "critical pattern; meaningful from few occurrences",
                )
            return PatternStatus.ACCEPTED, "critical pattern without a knowledge mapping"
        if support.matches < config.min_support:
            return (
                PatternStatus.DETECTED,
                f"needs {config.min_support} matching experiences, has {support.matches}",
            )
        if support.independent_sources < config.min_independent_sources:
            return (
                PatternStatus.ANALYZED,
                f"needs {config.min_independent_sources} independent sources, has {support.independent_sources}",
            )
        if not draft.stability.stable:
            return PatternStatus.ANALYZED, f"unstable over time (drift {draft.stability.drift:.2f})"
        if support.model_assisted_share > 0.5:
            return PatternStatus.ANALYZED, "most supporting outcomes were evaluated by a model"
        if support.model_derived_share > 0.5:
            return PatternStatus.ANALYZED, "most supporting experiences were produced by a model"
        if not eligible:
            return (
                PatternStatus.ACCEPTED,
                "accepted as an informative pattern; not synthesized into knowledge",
            )
        return (
            PatternStatus.ELIGIBLE_FOR_SYNTHESIS,
            "meets support, independence and stability requirements",
        )

    def write(
        self, pattern: Pattern, current: Pattern | None, actor: str | None, action: str
    ) -> list[Operation]:
        """Return the operations that persist a new pattern version."""
        runtime = self._runtime
        operations: list[Operation] = [
            Store.put(pattern, expected_revision=0 if current is None else _revision_of(current)),
            Store.insert(
                PatternVersion(
                    id=pattern.version_id,
                    scope=pattern.scope,
                    pattern=pattern,
                    recorded_at=pattern.updated_at,
                )
            ),
            runtime.audit(
                pattern.scope,
                subject_kind=Pattern.KIND,
                subject_id=pattern.id,
                action=action,
                actor=actor or "learnweave",
                reason=pattern.status_reason,
                details={"version": pattern.version, "status": pattern.status.value},
            ),
        ]
        if pattern.status not in _WITHOUT_EVIDENCE:
            operations.append(Store.insert(self._evidence(pattern)))
        return operations

    def _evidence(self, pattern: Pattern) -> Evidence:
        support = pattern.support
        baseline_successes = round((support.baseline_rate or 0.0) * support.baseline_size)
        return Evidence(
            id=pattern.evidence_ids[0],
            scope=pattern.scope,
            type=EvidenceType.STATISTICAL_ANALYSIS,
            relation=EvidenceRelation.SUPPORTS,
            subject_ids=(pattern.id,),
            summary=pattern.explanation,
            provenance=Provenance(
                source_id=ANALYSIS_SOURCE,
                source_kind=SourceKind.LEARNWEAVE,
                method=CollectionMethod.DERIVATION,
                derived_from=pattern.experience_ids[:100],
            ),
            source_credibility=0.85,
            origin_sources=pattern.support.sources or (ANALYSIS_SOURCE,),
            verification=(
                VerificationStatus.VERIFIED
                if support.verified_share == 1.0
                else VerificationStatus.UNVERIFIED
            ),
            observed_at=pattern.last_observed,
            recorded_at=pattern.updated_at,
            context={},
            reproducible=pattern.stability.stable and support.matches >= 2,
            statistic=None
            if support.trend is not None
            else Statistic(
                sample_size=support.sample_size,
                successes=min(round(support.rate * support.sample_size), support.sample_size),
                baseline_size=support.baseline_size,
                baseline_successes=min(baseline_successes, support.baseline_size),
                polarity=support.polarity,
            ),
            trend=support.trend,
            severity=pattern.risk,
            experience_refs=pattern.experience_ids,
            content_fingerprint=fingerprint([pattern.id, pattern.version]),
        )

    async def reevaluate(
        self,
        scope: Scope,
        pattern_ids: Iterable[str],
        survivors: Sequence[ExperienceView],
        *,
        actor: str,
        reason: str,
    ) -> tuple[list[Operation], tuple[str, ...], tuple[str, ...]]:
        """Recompute patterns from surviving experiences after a deletion.

        ``survivors`` must be the complete surviving history: a pattern absent
        from it is retired, so a partial history would retire patterns that
        older experiences still support. A pattern still detected in
        ``survivors`` receives a new version whose support, confidence,
        stability and eligibility come only from them, unless its current
        version already has exactly that content, so repeating a reassessment
        changes nothing. A pattern no longer detected, or whose detector is not
        configured, is retired so it can never be synthesized again. No
        pattern is created.

        Returns:
            The operations to commit, revised pattern ids and retired pattern ids.
        """
        drafts, _ = self.detect(scope, survivors)
        operations: list[Operation] = []
        revised: list[str] = []
        retired: list[str] = []
        for pattern_id in sorted(set(pattern_ids)):
            current = await self._runtime.store.get(Pattern, scope, pattern_id)
            if current is None or current.status in _TERMINAL:
                continue
            draft = drafts.get(pattern_id)
            if draft is None:
                pattern = self.ended(
                    current,
                    PatternStatus.RETIRED,
                    f"supporting experiences were deleted: {reason}",
                )
                operations.extend(self.write(pattern, current, actor, "pattern.retired"))
                retired.append(pattern_id)
                continue
            digest = _digest(draft)
            if current.content_digest == digest and current.status is not _PENDING:
                continue
            _, revision = await self.revise(
                scope, pattern_id, draft, current, actor, "pattern.reevaluated"
            )
            operations.extend(revision)
            revised.append(pattern_id)
        return operations, tuple(revised), tuple(retired)

    async def suspend(
        self, scope: Scope, pattern_ids: Iterable[str], *, actor: str, reason: str
    ) -> tuple[list[Operation], tuple[str, ...]]:
        """Mark patterns pending reassessment when the surviving history cannot be loaded completely.

        Their content is kept for reference but they are no longer eligible
        for synthesis and record no new evidence, until a complete
        reassessment or a later discovery versions them again.

        Returns:
            The operations to commit and the ids of the patterns left pending.
        """
        operations: list[Operation] = []
        pending: list[str] = []
        for pattern_id in sorted(set(pattern_ids)):
            current = await self._runtime.store.get(Pattern, scope, pattern_id)
            if current is None or current.status in _TERMINAL:
                continue
            pending.append(pattern_id)
            if current.status is _PENDING:
                continue
            pattern = self.ended(current, _PENDING, reason)
            operations.extend(self.write(pattern, current, actor, "pattern.reassessment_pending"))
        return operations, tuple(pending)


class PatternService:
    """Experience Intelligence domain."""

    def __init__(
        self,
        runtime: Runtime,
        experiences: ExperienceService,
        assistant: ModelAssistant | None,
        detectors: Sequence[PatternDetector] = DEFAULT_DETECTORS,
    ) -> None:
        self._runtime = runtime
        self._experiences = experiences
        self._assistant = assistant
        self._writer = PatternWriter(runtime, detectors)

    async def discover(self, request: DiscoverPatternsRequest) -> DiscoveryResult:
        """Detect patterns, version changed ones and retire unsupported ones.

        When the range exceeds ``max_records_per_run``, discovery reports an
        incomplete result without making changes. A complete time window
        cannot settle a pattern awaiting reassessment of the full history.

        Results are written only if no experience, observation or outcome of
        the scope changed while the history was read, so every pattern version
        reflects one consistent state of the source history. Discovery reads
        again when a concurrent source change intervened, and raises
        `ConflictError` when changes keep arriving.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.LEARN, "patterns.discover"
        )
        store = self._runtime.store
        for _ in range(_SNAPSHOT_ATTEMPTS):
            source = await store.source_revision(request.scope)
            population = await self._experiences.load(
                request.scope, since=request.since, until=request.until
            )
            if not population.complete:
                return DiscoveryResult(analysed_experiences=len(population.views), complete=False)
            full_history = request.since is None and request.until is None
            try:
                return await self.analyse(
                    request.scope,
                    population.views,
                    retire_missing=full_history and request.retire_missing,
                    full_history=full_history,
                    actor=request.principal,
                    source=source,
                )
            except ConflictError:
                continue
        raise ConflictError("experiences kept changing during discovery; retry later")

    async def analyse(
        self,
        scope: Scope,
        views: Sequence[ExperienceView],
        *,
        retire_missing: bool,
        full_history: bool,
        actor: str | None,
        source: int,
    ) -> DiscoveryResult:
        """Run every detector over ``views`` and persist the resulting pattern versions.

        ``source`` is the source clock read before ``views``; nothing is written
        if it moved since.
        """
        runtime = self._runtime
        writer = self._writer
        drafts, _ = writer.detect(scope, views)
        existing = {pattern.id: pattern for pattern in await runtime.store.find(Pattern, scope)}
        created, updated, unchanged, retired = [], [], [], []
        operations: list[Operation] = []
        for pattern_id, draft in sorted(drafts.items()):
            current = existing.get(pattern_id)
            digest = _digest(draft)
            if current is not None and current.status not in _TERMINAL:
                pending = current.status is _PENDING
                if (current.content_digest == digest and not pending) or (
                    pending and not full_history
                ):
                    unchanged.append(pattern_id)
                    continue
            _, revision = await writer.revise(scope, pattern_id, draft, current, actor)
            operations.extend(revision)
            (updated if current else created).append(pattern_id)
        if retire_missing:
            names = {detector.name for detector in writer.detectors}
            for pattern_id, current in sorted(existing.items()):
                if pattern_id in drafts or current.status in _TERMINAL:
                    continue
                if current.detection.detector not in names:
                    continue
                pattern = writer.ended(
                    current,
                    PatternStatus.RETIRED,
                    "no longer supported by the current experiences",
                )
                operations.extend(writer.write(pattern, current, actor, "pattern.retired"))
                retired.append(pattern_id)
        await runtime.store.commit(operations, source_guard=(scope, source))
        return DiscoveryResult(
            analysed_experiences=len(views),
            created=tuple(created),
            updated=tuple(updated),
            unchanged=tuple(unchanged),
            retired=tuple(retired),
        )

    async def get(self, request: GetPatternRequest) -> Pattern:
        """Return the current or a specific version of a pattern.

        Raises:
            NotFoundError: The pattern or version does not exist in the scope.
        """
        await self._runtime.authorize(request.principal, request.scope, Action.READ, "patterns.get")
        if request.version is not None:
            snapshot = await self._runtime.store.get(
                PatternVersion, request.scope, f"{request.pattern_id}@v{request.version}"
            )
            if snapshot is None:
                raise NotFoundError("pattern version not found")
            return snapshot.pattern
        return await self.require(request.scope, request.pattern_id)

    async def require(self, scope: Scope, pattern_id: str) -> Pattern:
        """Return the current pattern or raise `NotFoundError`."""
        pattern = await self._runtime.store.get(Pattern, scope, pattern_id)
        if pattern is None:
            raise NotFoundError("pattern not found")
        return pattern

    async def list(self, request: ListPatternsRequest) -> tuple[Pattern, ...]:
        """Return patterns matching the request."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "patterns.list"
        )
        patterns = [
            pattern
            for pattern in await self._runtime.store.find(Pattern, request.scope)
            if (not request.statuses or pattern.status in request.statuses)
            and (not request.types or pattern.type in request.types)
        ]
        patterns.sort(key=lambda pattern: (pattern.updated_at, pattern.id), reverse=True)
        return tuple(patterns[: request.limit])

    async def history(self, request: PatternHistoryRequest) -> tuple[Pattern, ...]:
        """Return every version of a pattern, oldest first."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "patterns.history"
        )
        versions = await self._runtime.store.find(
            PatternVersion, request.scope, field="pattern", value=request.pattern_id
        )
        if not versions:
            raise NotFoundError("pattern not found")
        return tuple(sorted((v.pattern for v in versions), key=lambda pattern: pattern.version))

    async def retire(self, request: RetirePatternRequest) -> Pattern:
        """Retire or supersede a pattern; its history is preserved.

        Raises:
            NotFoundError: The pattern or its replacement does not exist.
            InvalidRequestError: The pattern is already retired or superseded.
        """
        await self._runtime.authorize(
            request.principal, request.scope, Action.GOVERN, "patterns.retire"
        )
        if request.principal is not None and request.actor != request.principal:
            raise AccessDeniedError(
                "patterns.retire: the actor must be the authenticated principal"
            )
        current = await self.require(request.scope, request.pattern_id)
        if current.status in _TERMINAL:
            raise InvalidRequestError("the pattern is already retired or superseded")
        if request.superseded_by is not None:
            replacement = await self.require(request.scope, request.superseded_by)
            if replacement.id == current.id or replacement.status in _TERMINAL:
                raise InvalidRequestError("a replacement must be a different non-terminal pattern")
        status = (
            PatternStatus.RETIRED if request.superseded_by is None else PatternStatus.SUPERSEDED
        )
        pattern = self._writer.ended(current, status, request.reason)
        await self._runtime.store.commit(
            self._writer.write(pattern, current, request.actor, f"pattern.{status.value}")
        )
        return pattern

    async def explain(self, request: ExplainPatternRequest) -> PatternExplanation:
        """Return a plain-language explanation of a pattern."""
        await self._runtime.authorize(
            request.principal, request.scope, Action.READ, "patterns.explain"
        )
        pattern = await self.require(request.scope, request.pattern_id)
        from learnweave.integrations.assistant import deterministic_pattern_explanation

        if self._assistant is None:
            return deterministic_pattern_explanation(pattern, "no model provider is configured")
        return await self._assistant.explain_pattern(pattern)


def _revision_of(pattern: Pattern) -> int:
    return pattern.version

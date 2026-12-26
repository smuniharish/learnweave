"""Measure a synthetic LearnWeave workflow; run with python -m scripts.benchmark_learning."""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import tempfile
import tracemalloc
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING

from examples.http_503_recovery import (
    BAD_STEPS,
    CONTEXT,
    GOOD_STEPS,
    NOW,
    SCOPE,
    attempt,
    chaos_test,
)
from learnweave import Components, LearnWeave
from learnweave.consumption import RetrieveKnowledgeRequest
from learnweave.evidence import AssessEvidenceRequest
from learnweave.experiences import (
    DeleteExperiencesRequest,
    Experience,
    GetExperienceRequest,
    IngestExperiencesRequest,
    ListExperiencesRequest,
)
from learnweave.experiences.models import occurred_key
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.intelligence import DiscoverPatternsRequest
from learnweave.knowledge import KnowledgeType
from learnweave.learning import SynthesizeKnowledgeRequest
from learnweave.repositories import SQLiteRepository

if TYPE_CHECKING:
    from collections.abc import Awaitable


async def measure(
    path: Path, size: int, *, allocations: bool
) -> dict[str, str | float | int | dict[str, float] | None]:
    times: dict[str, float] = {}

    async def timed[T](label: str, operation: Awaitable[T]) -> T:
        start = perf_counter()
        result = await operation
        times[label] = round(perf_counter() - start, 6)
        return result

    repository = SQLiteRepository(path)
    components = Components(repository=repository, clock=lambda: NOW)
    ids: list[str] = []

    async with LearnWeave(components=components) as lw:
        if allocations:
            tracemalloc.start()
        start = perf_counter()
        for offset in range(0, size, 500):
            batch = tuple(
                attempt(
                    i,
                    GOOD_STEPS if i % 5 else BAD_STEPS,
                    ok=i % 13 != 0 if i % 5 else i % 7 == 0,
                )
                for i in range(offset, min(offset + 500, size))
            )
            result = await lw.experiences.ingest(
                IngestExperiencesRequest(scope=SCOPE, experiences=batch)
            )
            ids.extend(item.experience_id for item in result.items)
        times["generate_and_ingest"] = round(perf_counter() - start, 6)
        await timed(
            "indexed_lookup",
            repository.find(Experience.KIND, SCOPE.key, field="source", value="agent-1", limit=100),
        )
        latest = await timed(
            "first_page", lw.experiences.list(ListExperiencesRequest(scope=SCOPE, limit=100))
        )
        last = latest[-1].experience
        await timed(
            "repository_next_page",
            repository.page(
                Experience.KIND,
                SCOPE.key,
                field="occurred",
                limit=100,
                below=(occurred_key(last.occurred_at), last.id),
            ),
        )
        start = perf_counter()
        await asyncio.gather(
            *(
                lw.experiences.get(GetExperienceRequest(scope=SCOPE, experience_id=e))
                for e in ids[:100]
            )
        )
        times["concurrent_100_reads"] = round(perf_counter() - start, 6)
        discovery = await timed(
            "discovery", lw.patterns.discover(DiscoverPatternsRequest(scope=SCOPE))
        )
        if not discovery.complete:
            raise RuntimeError("benchmark requires a complete discovery")
        await timed("synthesis", lw.learning.synthesize(SynthesizeKnowledgeRequest(scope=SCOPE)))
        pending = await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE))
        procedure = next(a for a in pending if a.knowledge_type is KnowledgeType.PROCEDURAL)
        active = await lw.governance.review(
            ReviewKnowledgeRequest(
                scope=SCOPE,
                artifact_id=procedure.id,
                expected_version=procedure.version,
                decision=ReviewDecision.APPROVE,
                principal="benchmark-reviewer",
                reason="synthetic validation",
            )
        )
        await lw.evidence.record(chaos_test(active.id))
        await timed(
            "evidence_assessment",
            lw.evidence.assess(AssessEvidenceRequest(scope=SCOPE, subject_id=active.id)),
        )
        retrieved = await timed(
            "qualified_retrieval",
            lw.knowledge.retrieve(
                RetrieveKnowledgeRequest(scope=SCOPE, query=active.claim, context=CONTEXT)
            ),
        )
        if not retrieved.items:
            raise RuntimeError("benchmark did not retrieve its approved procedure")
        await timed(
            "deletion_and_reassessment",
            lw.experiences.delete(
                DeleteExperiencesRequest(
                    scope=SCOPE,
                    experience_ids=frozenset(active.source_experience_ids[:1]),
                    reason="other",
                )
            ),
        )
        peak = tracemalloc.get_traced_memory()[1] if allocations else None
        if allocations:
            tracemalloc.stop()
    return {
        "python": platform.python_version(),
        "system": platform.system(),
        "experience_count": size,
        "seconds": times,
        "ingest_records_per_second": round(size / times["generate_and_ingest"], 1),
        "traced_peak_bytes": peak,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=int, default=1_000)
    parser.add_argument(
        "--tracemalloc", action="store_true", help="trace Python allocations (adds overhead)"
    )
    args = parser.parse_args()
    if not 200 <= args.records <= 50_000:
        parser.error("--records must be between 200 and 50000")
    with tempfile.TemporaryDirectory(prefix="learnweave-benchmark-") as directory:
        result = asyncio.run(
            measure(Path(directory) / "learning.db", args.records, allocations=args.tracemalloc)
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

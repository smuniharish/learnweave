"""Routes support tickets to queues and records the result in LearnWeave."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from learnweave import LearnWeave, LearnWeaveConfig, Scope
from learnweave.core import Provenance, SourceKind
from learnweave.experiences import (
    ExperienceInput,
    ExperienceType,
    IngestExperiencesRequest,
    OutcomeInput,
    OutcomeStatus,
)
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="acme", namespace="support")


def routed(ticket_id: str, router: str, queue: str, *, resolved: bool) -> ExperienceInput:
    return ExperienceInput(
        type=ExperienceType.EXECUTION,
        description=f"Routed ticket {ticket_id} to {queue}",
        occurred_at=datetime.now(UTC),
        context={"queue": queue, "language": "en"},
        provenance=Provenance(source_id=router, source_kind=SourceKind.AGENT),
        external_id=ticket_id,
        outcome=OutcomeInput(
            status=OutcomeStatus.SUCCESS if resolved else OutcomeStatus.FAILURE,
            evaluator="helpdesk",
            provenance=Provenance(source_id="helpdesk", source_kind=SourceKind.TOOL),
        ),
    )


async def main() -> None:
    async with LearnWeave(LearnWeaveConfig()) as lw:
        await lw.experiences.ingest(
            IngestExperiencesRequest(
                scope=SCOPE,
                experiences=(routed("T-1", "router-a", "billing", resolved=True),),
            )
        )
        run = await lw.learning.run(RunLearningRequest(scope=SCOPE))
        print(run.status.value)


if __name__ == "__main__":
    asyncio.run(main())

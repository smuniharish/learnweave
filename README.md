<p align="center">
  <img src="docs/assets/logo.svg" alt="LearnWeave logo" width="96">
</p>

<h1 align="center">LearnWeave</h1>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.12%20%7C%203.13%20%7C%203.14-blue.svg" alt="Python 3.12 | 3.13 | 3.14">
  <img src="https://img.shields.io/badge/typing-typed-blue.svg" alt="Typed">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue.svg" alt="License: Apache 2.0"></a>
</p>

**A framework-agnostic experience-learning system that transforms execution
experience, feedback and validated evidence into reusable, context-aware
knowledge and capabilities.**

LearnWeave records what agents, people, applications and machines experienced,
finds what recurs, proposes claims, weighs independent evidence, puts reviewers
in charge of what becomes authoritative, and keeps re-checking that knowledge
as tools, suppliers and conditions change. Validated, repeatable procedures can
be promoted to skills.

Its founding rule: **knowledge is an evidence-backed claim with context,
applicability, temporal validity, provenance and a history of reassessment.** A
successful run, a repeated observation, a model-written explanation or a search
hit is never knowledge on its own.

> **Status:** `0.1.0` is in development and has not been published to PyPI.
> Install from a local checkout until the first release.

<p align="center">
  <img src="docs/assets/diagrams/architecture-overview.png" alt="LearnWeave architecture" width="720">
</p>

## Highlights

- **Evidence, not anecdotes.** Copies of one source are not independent
  evidence, and contradictions are kept. Evidence strength, confidence,
  validation, freshness, applicability and effectiveness stay separate signals.
- **Governed by design.** Nothing becomes active knowledge without passing
  policy, and by default a human reviewer. A model can draft wording; it can
  never create evidence, verify an observation or activate anything.
- **Knowledge that ages honestly.** Bitemporal history, review intervals,
  expiry and decay are independent. Evidence, change, drift, usage, policy,
  external events and time all trigger reassessment. History is superseded,
  never overwritten.
- **Retrieval you can trust.** [RetrievalLoom](https://github.com/smuniharish/retrievalloom)
  ranks; LearnWeave decides. Every result is re-checked against the
  authoritative record, so a stale index never resurrects revoked knowledge.
- **From knowledge to skills.** Promotion eligibility, proposals, approval and
  lifecycle synchronization, with the skill lifecycle itself handled by
  [AGSkillManager](https://github.com/smuniharish/agskillmanager).
- **No infrastructure required.** One async Python package with in-memory or
  SQLite storage. No broker, vector database or graph database to run.

## Install

```bash
uv pip install .              # core
uv pip install ".[skills]"    # with AGSkillManager skill promotion
```

LearnWeave supports Python 3.12, 3.13 and 3.14. Skill management is enabled by
default; without the `skills` extra, skill operations raise a clear
`OptionalDependencyError` and everything else works. Disable it explicitly with
`SkillsConfig(enabled=False)`.

## Quick start

```python
import asyncio

from learnweave import LearnWeave, LearnWeaveConfig, Scope
from learnweave.config import SkillsConfig
from learnweave.consumption import RetrieveKnowledgeRequest
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="acme", namespace="ops")


async def main() -> None:
    config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
    async with LearnWeave(config) as lw:
        # 1. Ingest experiences (see examples/quickstart.py for full inputs).
        # 2. Learn: detect patterns and propose knowledge.
        await lw.learning.run(RunLearningRequest(scope=SCOPE))

        # 3. A reviewer approves a candidate.
        for candidate in await lw.governance.review_queue(ReviewQueueRequest(scope=SCOPE)):
            await lw.governance.review(
                ReviewKnowledgeRequest(
                    scope=SCOPE,
                    artifact_id=candidate.id,
                    expected_version=candidate.version,
                    decision=ReviewDecision.APPROVE,
                    principal="sre-lead",
                    reason="matches the runbook",
                )
            )

        # 4. Retrieve only eligible, in-scope, currently valid knowledge.
        found = await lw.knowledge.retrieve(
            RetrieveKnowledgeRequest(scope=SCOPE, query="recover from 503")
        )
        for item in found.items:
            print(item.artifact.claim)


asyncio.run(main())
```

Every public operation is async and takes one validated request object. The
complete runnable version is [`examples/quickstart.py`](examples/quickstart.py);
nineteen more illustrative scenarios in [`examples/`](examples) cover agent
systems, software engineering, business operations, finance and risk,
healthcare, manufacturing, logistics, cybersecurity, education and physical
engineering on the same core.

## What LearnWeave is not

LearnWeave is not an agent runtime, a model-training platform, a retrieval
engine, a vector database, a workflow engine or a skill-file generator. It uses
RetrievalLoom for all retrieval and AGSkillManager for the skill lifecycle, and
stays the authority on what is known, how well, where and until when.

## Documentation

The documentation sources are in [`docs/`](docs): getting started, concepts,
guides, architecture, the security model and the API reference. Build them
locally with `uv run zensical serve`.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

Apache License 2.0. See [LICENSE](LICENSE).

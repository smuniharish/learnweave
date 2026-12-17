<p align="center">
  <img src="https://raw.githubusercontent.com/smuniharish/learnweave/main/docs/assets/logo.svg" alt="LearnWeave logo" width="96">
</p>

<h1 align="center">LearnWeave</h1>

<p align="center">
  <a href="https://github.com/smuniharish/learnweave/actions/workflows/ci.yml"><img src="https://github.com/smuniharish/learnweave/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://learnweave.readthedocs.io/"><img src="https://readthedocs.org/projects/learnweave/badge/?version=latest" alt="Documentation"></a>
  <a href="https://pypi.org/project/learnweave/"><img src="https://img.shields.io/pypi/v/learnweave.svg" alt="PyPI"></a>
  <a href="https://pypi.org/project/learnweave/"><img src="https://img.shields.io/badge/python-3.12%20%7C%203.13%20%7C%203.14-blue.svg" alt="Python 3.12 | 3.13 | 3.14"></a>
  <img src="https://img.shields.io/badge/coverage-100%25-brightgreen.svg" alt="Coverage 100%">
  <img src="https://img.shields.io/badge/typing-typed-blue.svg" alt="Typed">
  <a href="https://github.com/smuniharish/learnweave/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue.svg" alt="License: Apache 2.0"></a>
</p>

**Turn what your agents, people and workflows experience into knowledge you
can trust, with the evidence, review and expiry that trust requires.**

Agents, people, workflows and machines repeat the same work every day. Most of
what they learn is lost, or it is written down as notes nobody trusts: a fix
that worked once, a guess that hardened into a rule, a runbook that went out of
date.

LearnWeave is a Python library that keeps that knowledge honest. It records
what happened, finds what recurs and proposes claims. It then weighs
independent evidence, lets reviewers decide what becomes authoritative, and
keeps re-checking that knowledge as tools, suppliers and conditions change.
When your agent asks what to do, it gets only knowledge that is approved,
current and applicable to its situation, with the reasons attached.

<p align="center">
  <img src="https://raw.githubusercontent.com/smuniharish/learnweave/main/docs/assets/diagrams/architecture-overview.png" alt="LearnWeave architecture" width="720">
</p>

## Why LearnWeave

Memory stores and RAG pipelines answer "what text is similar to this
question?". LearnWeave answers a different one: "what do we actually know
here, how well, and is it still true?". Its founding rule is that **knowledge
is an evidence-backed claim with context, applicability, temporal validity,
provenance and a history of reassessment.** A successful run, a repeated
observation, a model-written explanation or a search hit is never knowledge on
its own.

- **Evidence, not anecdotes.** Copies of one source are not independent
  evidence, and contradictions are kept. Evidence strength, confidence,
  validation, freshness, applicability and effectiveness stay separate
  signals, so a weak one is never averaged away.
- **Governed by design.** Nothing becomes active knowledge without passing
  policy, and by default a human reviewer. A model can draft wording; it can
  never create evidence, verify an observation or activate anything.
- **Knowledge that ages honestly.** Review intervals, expiry and decay are
  independent. Evidence, change, drift, usage, policy, external events and
  time all trigger reassessment, and history is superseded, never overwritten.
- **Retrieval you can trust.** [RetrievalLoom](https://github.com/smuniharish/retrievalloom)
  ranks; LearnWeave decides. Every result is re-checked before it is
  returned, so a stale index never brings back revoked knowledge.
- **Scoped and erasable.** Tenant and namespace isolation, fail-closed access
  policies, and deletion that withdraws what was learned from the deleted
  data.
- **No infrastructure required.** One async Python package with in-memory or
  SQLite storage. No broker, vector database or graph database to run.

## Who it is for

Teams building agents, assistants or operational tooling that should get
better from experience without quietly learning the wrong thing: platform and
SRE teams turning incidents into runbooks, support teams capturing resolutions,
and anyone who needs to show why a piece of guidance was trusted at the time.

## Install

```bash
pip install learnweave
# or
uv add learnweave
```

LearnWeave supports Python 3.12, 3.13 and 3.14.

## Quick start

```python
import asyncio

from learnweave import LearnWeave, Scope
from learnweave.consumption import RetrieveKnowledgeRequest
from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
from learnweave.orchestration import RunLearningRequest

SCOPE = Scope(tenant_id="acme", namespace="ops")


async def main() -> None:
    async with LearnWeave() as lw:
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
complete runnable version is [`examples/quickstart.py`](https://github.com/smuniharish/learnweave/blob/main/examples/quickstart.py);
nineteen more scenarios in [`examples/`](https://github.com/smuniharish/learnweave/tree/main/examples) cover agent
systems, software engineering, business operations, finance and risk,
healthcare, manufacturing, logistics, cybersecurity, education and physical
engineering on the same core. All of them run offline by default.

## Agent Skills for coding agents

Two [Agent Skills](https://agentskills.io) teach coding agents such as Claude
Code, Codex, Cursor and GitHub Copilot to use LearnWeave correctly.
`learnweave` covers adding it to an application, and `learnweave-extend`
covers writing detectors, storage backends and other extensions. Each comes
with an offline setup check and tested templates.

```bash
npx skills add smuniharish/learnweave
```

See [Agent Skills](https://learnweave.readthedocs.io/en/latest/agent-skills/)
for other ways to install them.

## What LearnWeave is not

LearnWeave is not an agent runtime, a model-training platform, a retrieval
engine, a vector database, a workflow engine or a skill-file generator. It
works alongside the framework you already use and stays the authority on what
is known, how well, where and until when. If you only need search over
documents, use RetrievalLoom directly.

## Downloads

<p>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bsum%2528count%2529%2Bv%2BFROM%2Bpypi.pypi_downloads_per_day%2BWHERE%2Bproject%253D%2527learnweave%2527%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=downloads&amp;color=blue&amp;cacheSeconds=3600" alt="Total downloads"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bsum%2528count%2529%2Bv%2BFROM%2Bpypi.pypi_downloads_per_day%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bdate%2B%253E%253D%2BtoStartOfWeek%2528today%2528%2529%252C%2B1%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=this+week&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads this week"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bsum%2528count%2529%2Bv%2BFROM%2Bpypi.pypi_downloads_per_day%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bdate%2B%253E%253D%2BtoStartOfMonth%2528today%2528%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=this+month&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads this month"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bsum%2528count%2529%2Bv%2BFROM%2Bpypi.pypi_downloads_per_day%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bdate%2B%253E%253D%2BtoStartOfYear%2528today%2528%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=this+year&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads this year"></a>
</p>
<p>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528toString%2528y%2529%252C%2B%2527%253A%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2BtoYear%2528date%2529%2By%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day%2BWHERE%2Bproject%253D%2527learnweave%2527%2BGROUP%2BBY%2By%2BORDER%2BBY%2By%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=by+year&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads by year"></a>
</p>
<p>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527A%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+A&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries A"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527B%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+B&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries B"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527C%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+C&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries C"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527D%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+D&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries D"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527E%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+E&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries E"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527F%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+F&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries F"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527G%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+G&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries G"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527H%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+H&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries H"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527I%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+I&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries I"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527J%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+J&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries J"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527K%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+K&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries K"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527L%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+L&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries L"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527M%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+M&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries M"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527N%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+N&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries N"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527P%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+P&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries P"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527R%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+R&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries R"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527S%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+S&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries S"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527T%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+T&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries T"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527U%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+U&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries U"></a>
  <a href="https://clickpy.clickhouse.com/dashboard/learnweave"><img class="off-glb" src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fsql-clickhouse.clickhouse.com%2F%3Fuser%3Ddemo%26query%3DSELECT%2Bif%2528empty%2528s%2529%252C%2B%2527none%2Byet%2527%252C%2Bs%2529%2Bv%2BFROM%2B%2528SELECT%2BarrayStringConcat%2528groupArray%2528concat%2528country_code%252C%2B%2527%2B%2527%252C%2BtoString%2528c%2529%2529%2529%252C%2B%2527%2B%257C%2B%2527%2529%2Bs%2BFROM%2B%2528SELECT%2Bcountry_code%252C%2Bsum%2528count%2529%2Bc%2BFROM%2Bpypi.pypi_downloads_per_day_by_version_by_country%2BWHERE%2Bproject%253D%2527learnweave%2527%2BAND%2Bcountry_code%2BLIKE%2B%2527V%2525%2527%2BGROUP%2BBY%2Bcountry_code%2BORDER%2BBY%2Bc%2BDESC%2529%2529%2BFORMAT%2BJSON&amp;query=%24.data%5B0%5D.v&amp;label=countries+V&amp;color=blue&amp;cacheSeconds=3600" alt="Downloads from countries V"></a>
</p>

The counts come from the public ClickHouse PyPI dataset, which refreshes daily
and may be about a day behind. Shields caches badge images for up to an hour;
GitHub may cache them longer. Weeks start on Monday (UTC). For interactive
charts, visit the [ClickPy dashboard](https://clickpy.clickhouse.com/dashboard/learnweave).

## Documentation

Read the documentation at [learnweave.readthedocs.io](https://learnweave.readthedocs.io/):
[getting started](https://learnweave.readthedocs.io/en/latest/getting-started/), [concepts](https://learnweave.readthedocs.io/en/latest/concepts/),
[guides](https://learnweave.readthedocs.io/en/latest/guides/), the [security model](https://learnweave.readthedocs.io/en/latest/security/) and the
[API reference](https://learnweave.readthedocs.io/en/latest/api/).

## Contributing and security

See [CONTRIBUTING.md](https://github.com/smuniharish/learnweave/blob/main/CONTRIBUTING.md) and
[SECURITY.md](https://github.com/smuniharish/learnweave/blob/main/SECURITY.md).

## License

Apache License 2.0. See [LICENSE](https://github.com/smuniharish/learnweave/blob/main/LICENSE).
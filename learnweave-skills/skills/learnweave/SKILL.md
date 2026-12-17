---
name: learnweave
description: >-
  Use this skill when adding LearnWeave to a Python application or agent, or
  when working with LearnWeave already in a project: recording executions,
  feedback, observations and outcomes as experiences, running learning to turn
  them into patterns and knowledge, reviewing and approving knowledge,
  retrieving applicable knowledge with context, recording whether it helped,
  deleting experiences by external ID, and configuring SQLite storage, access
  policies and governance for production. Also use it when knowledge never
  reaches review, retrieval returns nothing, or a deletion or learning run
  fails. Do not use it to write a custom pattern detector, storage backend,
  access policy, event sink or model provider (use learnweave-extend), to
  build a search engine, or to fine-tune or train a model.
license: Apache-2.0
compatibility: >-
  Python 3.12 to 3.14 with learnweave 0.2.x installed, which brings
  RetrievalLoom, Pydantic and httpx. scripts/verify_setup.py runs offline in
  the project's Python environment.
metadata:
  version: "0.2.1"
  documentation: "https://learnweave.readthedocs.io"
---

# learnweave

LearnWeave turns what an application or agent experienced into knowledge it
can reuse. Experiences go in with provenance; learning runs find patterns,
assess the evidence and propose knowledge; people approve it; retrieval returns
only active knowledge whose conditions match the caller's context. Every
public operation takes one validated request object and is a coroutine.

## Workflow

Copy this checklist and keep it current:

```text
- [ ] 1. verify_setup.py passes
- [ ] 2. One LearnWeave instance per process, opened with async with
- [ ] 3. Experiences ingested with provenance and an external_id
- [ ] 4. Learning runs and knowledge reaches review
- [ ] 5. Retrieval passes the context the knowledge conditions on
- [ ] 6. Usage recorded against the retrieved version
- [ ] 7. Project tests and verify_setup.py pass again
```

1. From the project's Python environment, run this skill's setup check:
   `python scripts/verify_setup.py`. Fix every `FAIL` line first. It runs the
   whole flow offline against a temporary SQLite file; add `--json` for one
   JSON object.
2. Install with `pip install learnweave`. Create one instance per process and
   share it. Choose a `Scope` per tenant and domain; nothing crosses scopes.

   ```python
   from pathlib import Path

   from learnweave import LearnWeave, LearnWeaveConfig, Scope
   from learnweave.config import StorageConfig

   config = LearnWeaveConfig(storage=StorageConfig(path=Path("var/learnweave.db")))
   scope = Scope(tenant_id="acme", namespace="ops")

   async with LearnWeave(config) as lw:
       ...
   ```

3. Ingest where the application already knows what happened. Provenance is
   required. Set `external_id` to your own identifier so the experience can be
   deleted later without knowing LearnWeave's identifier.

   ```python
   from learnweave.core import Provenance, SourceKind
   from learnweave.experiences import (
       ExperienceInput,
       ExperienceType,
       IngestExperiencesRequest,
       OutcomeInput,
       OutcomeStatus,
   )

   await lw.experiences.ingest(
       IngestExperiencesRequest(
           scope=scope,
           experiences=(
               ExperienceInput(
                   type=ExperienceType.RECOVERY,
                   description="Recovered from HTTP 503 on the payments API",
                   occurred_at=finished_at,
                   context={"error_code": 503, "service": "payments-api"},
                   provenance=Provenance(source_id="agent-7", source_kind=SourceKind.AGENT),
                   external_id=run_id,
                   steps=("wait 2 seconds", "retry with backoff", "verify the health check"),
                   outcome=OutcomeInput(
                       status=OutcomeStatus.SUCCESS,
                       evaluator="http-monitor",
                       provenance=Provenance(source_id="http-monitor", source_kind=SourceKind.TOOL),
                   ),
               ),
           ),
       )
   )
   ```

4. Learn, then review. A run discovers patterns, assesses evidence and
   proposes knowledge. Knowledge that meets the governance policy waits in the
   review queue; approve it as a person, passing the version you reviewed.

   ```python
   from learnweave.governance import ReviewDecision, ReviewKnowledgeRequest, ReviewQueueRequest
   from learnweave.orchestration import RunLearningRequest

   run = await lw.learning.run(RunLearningRequest(scope=scope, idempotency_key="nightly-2026-01-05"))
   for artifact in await lw.governance.review_queue(ReviewQueueRequest(scope=scope)):
       await lw.governance.review(
           ReviewKnowledgeRequest(
               scope=scope,
               artifact_id=artifact.id,
               expected_version=artifact.version,
               decision=ReviewDecision.APPROVE,
               principal="alice",
               reason="matches the runbook",
           )
       )
   ```

   If the queue is empty, read [references/governance.md](references/governance.md).
5. Retrieve with the context the knowledge depends on. Missing context
   excludes knowledge as `unknown_applicability` and adds a warning; it does
   not raise.

   ```python
   from learnweave.consumption import RetrieveKnowledgeRequest

   result = await lw.knowledge.retrieve(
       RetrieveKnowledgeRequest(
           scope=scope,
           query="payments API returns 503",
           context={"error_code": 503, "service": "payments-api"},
       )
   )
   for item in result.items:
       use(item.artifact.claim)
   ```

6. Record whether applied knowledge helped, against the version you retrieved:
   `lw.evaluation.record_usage(RecordUsageRequest(scope=..., artifact_id=...,
   artifact_version=item.artifact.version, consumer=..., outcome=UsageOutcome.SUCCESS))`.
7. Copy `assets/test_learning_flow.py` into the project's tests and adapt
   `attempt`. Run the project's tests, then `python scripts/verify_setup.py`
   again. Do not report the task done until both pass.

## Read more only when needed

| Task | Read |
| --- | --- |
| Exact request models, facade methods and enumerations | [references/API.md](references/API.md) |
| Knowledge stuck in `assessed`, review rules, governance policies | [references/governance.md](references/governance.md) |
| Empty retrieval, conditions, consumer policies, the index | [references/retrieval.md](references/retrieval.md) |
| SQLite, restarts, deleting experiences, deletion events | [references/storage-and-deletion.md](references/storage-and-deletion.md) |
| Access policies, production settings, model endpoints | [references/production.md](references/production.md) |
| An error, a partial learning run, or unexpected results | [references/TROUBLESHOOTING.md](references/TROUBLESHOOTING.md) |

## Rules

- **Never weaken governance to make a test pass.** Lower a threshold only for
  a knowledge type the owner agrees is low impact, in its own
  `GovernancePolicy`, never in the fallback policy.
- **Record what happened, not what you hope.** Outcomes come from an evaluator
  that observed them. Do not mark runs successful to grow support.
- **Keep secrets and personal data out of experiences.** Reference people and
  documents by identifier. Deletion cannot reach backups, logs or a model
  provider that already received the text.
- **Authenticate before LearnWeave.** It authorizes the `principal` you pass;
  it never checks who the caller is.

## Gotchas

- Open the instance with `async with` (or `start()`) before the first
  operation. After `close()` operations raise `ClosedError`, and a closed
  instance cannot be reopened; create a new one.
- `LearnWeaveConfig()` with no storage path keeps everything in memory and
  loses it when the process ends. `Deployment.PRODUCTION` refuses it.
- An experience is identified by scope, `provenance.source_id` and
  `external_id`. Ingest does not raise for repeats: each item in the result
  reports `created`, `duplicate` (identical, ignored) or `conflict` (changed
  content, not stored). Check the statuses, and change a stored experience
  with `experiences.correct`.
- Delete by your identifiers with
  `DeleteExperiencesRequest(external_refs=frozenset({ExternalReference(source_id=..., external_id=...)}), reason=...)`.
  Do not rebuild LearnWeave's identifiers yourself.
- `review` needs the current `expected_version`; a stale one raises
  `ConflictError`. Reload the artifact and retry.
- Only `ACTIVE` knowledge is retrieved. Approving is what activates it under
  the default policies.
- `RetrieveKnowledgeRequest` and `RetrievedKnowledge` live in
  `learnweave.consumption`, though you call them through `lw.knowledge`.
- A run that stops partway reports `partial`; run again with the same
  `idempotency_key` to resume it.

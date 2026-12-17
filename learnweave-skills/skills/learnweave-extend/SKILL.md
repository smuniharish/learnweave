---
name: learnweave-extend
description: >-
  Use this skill when extending LearnWeave with a custom component: a
  PatternDetector that finds patterns the built-in detectors miss, a
  Repository for PostgreSQL, MySQL, DynamoDB, MongoDB or another database, an
  AccessPolicy that delegates to an existing authorization service, an
  EventSink for Kafka, SQS, webhooks or another queue, or a ModelProvider for
  an SDK or a non-chat-completions endpoint. Also use it to test or debug such
  a component: failing repository contract checks, a detector that produces
  no patterns, or production start-up refusing a custom repository. Do not use
  it to add LearnWeave to an application, ingest experiences, review or
  retrieve knowledge, or configure the bundled SQLite storage (use
  learnweave), or to build a search engine.
license: Apache-2.0
compatibility: >-
  Python 3.12 to 3.14 with learnweave 0.2.x installed (pip install
  learnweave). The templates and scripts run offline and need no database
  driver.
metadata:
  version: "0.2.0"
  documentation: "https://learnweave.readthedocs.io"
---

# Extending LearnWeave

LearnWeave takes its replaceable parts through `Components`. Each is an
abstract base class with a small contract:

| Component | Base class | Passed as |
| --- | --- | --- |
| Pattern detector | `learnweave.intelligence.PatternDetector` | `Components(detectors=(...))` |
| Storage | `learnweave.repositories.Repository` | `Components(repository=...)` |
| Authorization | `learnweave.core.AccessPolicy` | `Components(access_policy=...)` |
| Change notifications | `learnweave.core.EventSink` | `Components(event_sink=...)` |
| Model service | `learnweave.integrations.ModelProvider` | `Components(model_provider=...)` |

Retrieval is RetrievalLoom's job. Never add a second search, ranking or
embedding path; pass a configured RetrievalLoom engine as
`Components(retrieval_engine=...)` instead.

Pick the workflow that matches the task.

## Workflow: a pattern detector

1. Write down the observation the detector should report, which context key
   groups experiences, and which outcomes count. Check first that no
   built-in detector already finds it: `ProcedureDetector`,
   `OutcomeAssociationDetector`, `PreferenceDetector`, `PerformanceDetector`,
   `TrendDetector`, `TemporalDetector`, `AnomalyDetector` and
   `CriticalEventDetector` in `learnweave.intelligence`.
2. Copy `assets/detector_template.py`. Rename the class and `name`, and
   replace the grouping rule. Keep the output deterministic, reference
   experiences by ID, and phrase the claim as an observation, never a cause.
3. Copy `assets/test_detector.py`, replace `ticket` and `TICKETS` with data
   shaped like the project's experiences, and adapt the assertions. Run it.
4. Register it. `Components(detectors=...)` replaces the built-in set, so list
   every detector you still want:
   `Components(detectors=(ProcedureDetector(), MyDetector()))`.

Read [references/detector.md](references/detector.md) for each `PatternDraft`
field, support and stability statistics, and why a detector's patterns may
not reach review.

## Workflow: a storage backend

1. Copy `assets/repository_template.py`. Replace each dictionary operation
   with the database call its comment names. Keep the key
   `(kind, scope, id)`, the orderings, and the atomic `commit`.
2. Override `durability`. Return `Durability.DURABLE` only if a committed
   batch survives a process or host restart; production refuses anything
   else.
3. From the project root, run
   `python <skill>/scripts/check_repository.py module:factory`, where `factory`
   returns a new, empty repository on a disposable database. Fix the first
   broken promise and rerun until every promise holds. Read
   [references/repository.md](references/repository.md) when a failure is
   unclear or for the reference table layout.
4. Copy `assets/test_repository_contract.py` into the project's tests, point
   `make_repository` at the factory, and keep it in CI.

## Workflow: policies, events and model providers

Read [references/policies-and-events.md](references/policies-and-events.md)
for `AccessPolicy` and `EventSink`, and
[references/model-provider.md](references/model-provider.md) for
`ModelProvider`. Each is a few methods; test each one through a real
`LearnWeave` instance, not in isolation.

## Checklist before you finish

- [ ] The component is passed through `Components`, not patched into internals.
- [ ] A detector's tests run through `lw.learning.run` and check the review queue.
- [ ] `check_repository.py` reports every promise held against the real database.
- [ ] A durable repository declares `Durability.DURABLE`; nothing else does.
- [ ] Access policies fail closed and implement `identify` for human reviewers.
- [ ] The project's own tests pass.

## Gotchas

- Imports from `learnweave.core.models`, `learnweave.core.runtime` or other
  internal modules are not public API. Use the package-level exports shown
  above.
- Detectors are synchronous and must not do I/O. They see current experiences
  oldest first in `context.views`.
- The `signature` identifies a pattern across runs. If it changes, LearnWeave
  sees a new pattern and loses the old one's history.
- Governance still applies: a detector's patterns reach review only when the
  evidence meets the policy. Do not lower thresholds to make a template pass.
- `LearnWeave` closes the repository passed to it; do not close it yourself.
  It does not close a retrieval engine you pass.
- A repository's `commit` must apply every operation or none, including when
  the caller is cancelled; a partial write corrupts learned state.
- An access policy that raises denies the operation. Keep it fast; it runs on
  every call.
- A custom `ModelProvider` still needs `LearnWeaveConfig.model`, whose limits
  apply.

## Files

- `assets/detector_template.py` and `assets/test_detector.py`: a detector to
  copy, and tests that run it through a learning run.
- `assets/repository_template.py` and `assets/test_repository_contract.py`: a
  repository shaped like one table, and the twelve promises it must keep.
- `scripts/check_repository.py`: runs the contract against any repository
  factory without pytest. Run `--help` for options; `--json` prints one
  object. Exit codes are 0 (all held), 1 (a promise broken) and 2 (factory
  not loadable or not a `Repository`).
- [references/detector.md](references/detector.md): `PatternDraft`,
  statistics, determinism, testing.
- [references/repository.md](references/repository.md): the methods, table
  layout, ordering, durability, migrations.
- [references/policies-and-events.md](references/policies-and-events.md):
  access policies, human identity, event sinks, deletion delivery.
- [references/model-provider.md](references/model-provider.md): the provider
  contract, errors, limits.

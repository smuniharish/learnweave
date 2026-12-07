# Architecture

LearnWeave is a modular monolith: one installable library, ten domains, one
authoritative store, and two external collaborators. RetrievalLoom does all
retrieval and AGSkillManager owns the skill lifecycle.

![Architecture overview](../assets/diagrams/architecture-overview.png){ .diagram }

## Domains

| Domain | Package | Responsibility |
| --- | --- | --- |
| Experience management | `learnweave.experiences` | Ingest, correct and delete experiences, observations and outcomes |
| Experience intelligence | `learnweave.intelligence` | Deterministic pattern detection, pattern versions and lifecycle |
| Learning and synthesis | `learnweave.learning`, `learnweave.knowledge` | Turn accepted patterns into candidates and versioned knowledge |
| Evidence and assessment | `learnweave.evidence` | Record evidence and weigh it into a strength, kept apart from confidence |
| Temporal intelligence | `learnweave.temporal` | Freshness, validity windows, triggers and reassessment |
| Knowledge governance | `learnweave.governance` | Policies, review, lifecycle transitions and audit |
| Knowledge consumption | `learnweave.consumption` | Index synchronization and qualification of RetrievalLoom results |
| Learning evaluation | `learnweave.evaluation` | Usage outcomes and operational effectiveness |
| Learning orchestration | `learnweave.orchestration` | Bounded, idempotent, resumable learning runs |
| Skill management | `learnweave.skills` | Eligibility, proposals, promotion and synchronization |

Shared foundations live in `learnweave.core` (models, scope, provenance,
runtime, security, resilience), `learnweave.repositories` (the storage
boundary), `learnweave.config` and `learnweave.errors`. Adapters for external
systems live in `learnweave.integrations`.

## How the parts fit

- **One runtime.** Services share a small runtime that holds the configuration,
  clock, store, access policy, event sink and a bounded runner for external
  calls. There is no dependency-injection framework and no service locator; the
  facade wires services explicitly.
- **One write path.** Every change is a single repository commit of new
  records, versions and audit entries. Services never mutate a stored record.
- **Domain events after commit.** Events describe committed changes and are
  advisory. The audit trail is the record of truth.
- **Integrations behind narrow boundaries.** Each external system is reached
  through one adapter: `RetrievalLoomIndex` for RetrievalLoom (which accepts a
  caller-configured engine), the `SkillGateway` port for AGSkillManager, the
  `ModelProvider` port for a model, and the `Repository` port for storage.
  Domain models never contain external types.

## Read further

- [Boundaries](boundaries.md): what LearnWeave owns, and what RetrievalLoom and
  AGSkillManager own.
- [Design decisions](decisions.md): the choices that shape the system, and the
  alternatives we rejected.
- [Security](../security.md): the threat model and controls.

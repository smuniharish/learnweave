# Architecture

LearnWeave is one installable library that turns experience into governed,
evidence-backed knowledge. It owns the learning responsibilities end to end
and delegates two problems to systems built for them: RetrievalLoom finds
relevant knowledge, and AGSkillManager manages skills.

![Architecture overview](../assets/diagrams/architecture-overview.png){ .diagram }

## Capabilities

| Capability | What it does |
| --- | --- |
| Experience collection | Ingests experiences with mandatory scope and provenance; corrections supersede rather than overwrite |
| Observation and outcome processing | Records what was observed and how it ended; verification and evaluation are kept separate from the claim |
| Pattern discovery | Finds regularities across experiences with explainable statistics and caveats |
| Knowledge synthesis | Turns accepted patterns into candidate knowledge with conditions, provenance and versions |
| Evidence and confidence | Weighs supporting and contradicting evidence; strength, confidence and direction stay separate |
| Governance and authorization | Applies review policy, lifecycle transitions, access checks and the audit trail |
| Temporal reassessment | Tracks freshness and validity, and reassesses knowledge when evidence, usage or time demand it |
| Knowledge consumption | Qualifies retrieval results against authoritative state before anything is returned |
| Evaluation | Measures whether applied knowledge works and whether learning improves outcomes |
| Skill promotion (optional) | Decides whether knowledge should become a skill and hands it to AGSkillManager |

Learning runs combine these capabilities into bounded, idempotent and
resumable stages that the host application can schedule.

## External boundaries

| Collaborator | Role | Relationship |
| --- | --- | --- |
| [RetrievalLoom](https://retrievalloom.readthedocs.io/en/latest/) | Retrieval and ranking | Mandatory; the only retrieval engine LearnWeave uses |
| [AGSkillManager](https://github.com/smuniharish/agskillmanager) | Skill generation, validation, versioning, publication and discovery | Optional and disableable; LearnWeave calls it, never the reverse |
| Model providers | Drafting and explanation | Optional; output is untrusted and validated locally |
| Storage | Authoritative persistence | SQLite or in-memory built in; other databases through the `Repository` contract |
| Your application | Authentication, scheduling and use of knowledge | Supplies principals, an access policy and an event sink |

## Design principles

- **Authoritative state stays in LearnWeave.** The retrieval index and skill
  registry are projections that can be rebuilt or reconciled; they never
  decide what is trusted.
- **Every change is atomic and audited.** A change and its audit record are
  committed together, and history is versioned rather than overwritten.
- **Deterministic decisions.** Detection, evidence weighting, governance and
  temporal assessment do not depend on a model.
- **Failures are visible.** External calls are bounded, their results are
  recorded only when confirmed, and anything left incomplete is reported and
  retryable.

## Read further

- [Boundaries](boundaries.md): what LearnWeave owns, and what RetrievalLoom and
  AGSkillManager own.
- [Design decisions](decisions.md): the choices that shape the system, and the
  alternatives we rejected.
- [Security](../security.md): the threat model and controls.

# Concepts

LearnWeave turns experience into knowledge you can rely on, and keeps checking
that it still deserves that trust.

![Learning flow](../assets/diagrams/learning-flow.png){ .diagram }

| Concept | In one sentence |
| --- | --- |
| [Experiences](experiences.md) | An immutable record of what happened, where, when, under which conditions and how it was captured. |
| [Patterns](patterns.md) | A versioned regularity found across experiences, such as a procedure that usually works or an anomaly. |
| [Knowledge](knowledge.md) | A versioned claim with type, scope, applicability, confidence, validity window and lifecycle status. |
| [Evidence](evidence.md) | Independent support or contradiction, weighed into a strength that is kept apart from confidence and validation. |
| [Governance](governance.md) | Policies and people decide what becomes active, and every decision is audited. |
| [Temporal intelligence](temporal.md) | Knowledge ages, gets re-checked, and changes by new versions rather than overwrites. |
| [Consumption and retrieval](consumption.md) | RetrievalLoom ranks, LearnWeave qualifies, and consumers get knowledge with reasons and warnings. |
| [Skills](skills.md) | Validated, repeatable procedures can be promoted to AGSkillManager skills. |
| [Learning runs](orchestration.md) | Bounded, idempotent, resumable runs tie the steps together. |
| [Model assistance](model-assistance.md) | A model may draft and explain, never decide. |

## Principles

- **Knowledge is an evidence-backed claim** with context, applicability,
  temporal validity, provenance and a history of reassessment.
- **Every record has a scope.** A scope (`tenant_id`, `namespace`) is mandatory
  on every request and record, and nothing crosses it.
- **History is never rewritten.** Corrections, verifications, reassessments and
  lifecycle changes add records or versions; the previous state stays
  queryable.
- **Signals stay separate.** Evidence strength, claim confidence, validation
  status, freshness, applicability and operational effectiveness are distinct
  values, never one score.
- **Relevance is not truth, success is not causation, recency is not
  correctness.**
- **One request object per operation.** Every public operation takes a single
  validated request and returns a typed result.

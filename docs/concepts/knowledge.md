# Knowledge

A **knowledge artifact** is LearnWeave's authoritative record of something
known. A **knowledge candidate** is a claim that has been proposed but is not
yet authoritative.

## Types

`declarative`, `procedural`, `strategic`, `behavioral`, `constraint`, `tool`,
`failure`, `success`, `preference` and `coordination`. The type determines which
governance policy applies and whether the knowledge could ever become a
[skill](skills.md).

## What an artifact holds

| Group | Fields |
| --- | --- |
| Claim | The claim text and a structured `representation`, such as the procedure steps. |
| Where it applies | `scope` and `applicability` conditions over context, such as `error_code == 503`. |
| Why it is believed | Source experiences, source patterns, evidence references and the evidence assessment. |
| How sure | `confidence` and `uncertainty`, kept apart from evidence strength. |
| When it holds | `validity` (`valid_from`, `valid_until`, `expires_at`), `last_validated_at` and `review_after`. |
| How it may change | `volatility` and `risk`, which select the temporal profile and governance policy. |
| Status | Lifecycle status, contradictions, supersession links and provenance. |

## Lifecycle

![Knowledge lifecycle](../assets/diagrams/knowledge-lifecycle.png){ .diagram }

Every change, whether a transition, a reassessment or a revision, writes a new
immutable version. `knowledge.history` returns all versions and
`knowledge.as_of` returns the version that was current at a point in time.

- `candidate → assessed`: evidence is weighed against the governance policy.
- `assessed → pending_review`: thresholds are met, and a person must decide.
- `pending_review → validated → active`: a reviewer approves. With
  `auto_activate`, low-impact knowledge that meets the thresholds activates
  without a person.
- `active → suspended`: contradictions, failures in use, drift or a person.
  Suspended knowledge can be reactivated after review.
- `retired`, `revoked`, `superseded` and `rejected` are terminal. The record
  remains in history.

No model output can move knowledge along this path. Only governance, under
policy, can.

## How knowledge is synthesized

Synthesis is deterministic by default. Each detected pattern type has a rule
for the claim, type, representation and applicability, for example a recovery
procedure from a procedure pattern or a constraint from a failure association.
Evidence is recorded from the pattern's statistics, so its provenance points to
the pattern and its source experiences.

With `model_wording=True` and a configured model, the model may reword the
claim. The structure, evidence and status are unchanged, and the provenance
records the model. You can also propose knowledge directly with
`learning.propose`, for example a human-authored constraint. It follows the same
governance path.

## Applicability

`knowledge.applicability` evaluates the conditions against a context and returns
`applicable`, `not_applicable` or `unknown`, with the conditions that failed or
could not be checked. Missing context gives `unknown`, never a guess.

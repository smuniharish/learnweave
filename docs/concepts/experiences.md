# Experiences

An experience is the raw material of learning: something an agent, person,
application, workflow, tool, sensor, machine or external system did or saw.

## What an experience records

| Field | Purpose |
| --- | --- |
| `type` | `execution`, `interaction`, `observation`, `feedback`, `decision`, `experiment` or `recovery`. |
| `categories` | Open-ended labels, with well-known values such as `success`, `failure`, `tool_usage`, `preference` and `safety`. |
| `description`, `payload`, `steps` | What happened, in prose, structured data and ordered steps. |
| `occurred_at` / `recorded_at` | When it happened and when LearnWeave learned of it. They are independent. |
| `context` | The conditions, such as `{"error_code": 503, "service": "payments-api"}`. Patterns and applicability are expressed over context. |
| `scope` | Mandatory tenant and namespace. |
| `provenance` | Mandatory source identity, source kind, collection method and optional model provenance. |
| `actor`, `execution_ref`, `external_id` | Who acted, the run it belongs to, and the caller's idempotency identifier. |

Ingestion is idempotent. Re-sending the same `external_id` with the same content
reports `duplicate`, and different content under that identifier reports
`conflict`. Neither overwrites anything.

## Observations

An observation belongs to exactly one experience and states something that was
seen. It has a **category** (`factual`, `measurement`, `behavioral`, `error`,
`inference` and others), a **basis** (`direct`, `reported`, `derived`,
`inferred`, `imported`) and a **verification status** (`unverified`,
`verified`, `disputed`, `rejected`).

Verifying an observation records a new superseding observation; the original
stays as it was. An inferred observation is never silently treated as verified.

## Outcomes

Each experience has one canonical outcome. Its status is `success`, `failure`,
`partial`, `unknown`, `cancelled` or `not_applicable`. The **evaluator** (who
judged) and the **evaluation method** (`direct`, `rule_based`, `metric_based`,
`human`, `model_assisted`, `external`) are recorded separately, along with typed
metrics and units. Recording a new outcome supersedes the previous one.

An outcome says what happened, not why. LearnWeave never treats a successful
outcome as proof that the steps caused it.

## Corrections and deletion

`experiences.correct` records a correcting experience that supersedes the
original. Learning uses the correction; history keeps both.

`experiences.delete` removes experiences, their observations and outcomes to
honour retention or erasure obligations. Callers can name experiences by the
`external_id` and source they ingested them with, so they never need to know
LearnWeave's identifiers. Patterns derived from them are
recomputed from the surviving experiences, or retired when those no longer
support them, and derived knowledge is withdrawn for review. The request takes
a `DeletionReason` code rather than free text, so the deletion record cannot
itself retain erased content. The returned `DeletionImpact` names everything
affected. See
[Retention and deletion](../guides/storage.md#retention-and-deletion).

## Interpreting unstructured text

With a [model endpoint](../guides/model-endpoint.md) configured,
`experiences.interpret` drafts a structured `ExperienceInput` from free text,
such as a support ticket or an incident note. The draft is only a proposal:
observations extracted by the model are `inferred` and `unverified`, the
provenance records the model, and nothing is stored until you ingest it.

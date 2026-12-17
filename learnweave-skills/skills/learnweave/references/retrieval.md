# Retrieval

`lw.knowledge.retrieve` asks RetrievalLoom for candidates, then qualifies each
one against LearnWeave's authoritative state. Only qualified items are
returned; everything else is listed in `excluded` with a reason.

## Contents

- [Request](#request)
- [Reading the result](#reading-the-result)
- [Context and conditions](#context-and-conditions)
- [Consumer policies](#consumer-policies)
- [The index](#the-index)

## Request

```python
from learnweave.consumption import ConsumerPolicy, RetrieveKnowledgeRequest
from learnweave.core import RiskLevel

result = await lw.knowledge.retrieve(
    RetrieveKnowledgeRequest(
        scope=scope,
        query="payments API returns 503",
        context={"error_code": 503, "service": "payments-api"},
        top_k=5,
        policy=ConsumerPolicy(min_confidence=0.6, max_risk=RiskLevel.MEDIUM),
    )
)
```

`at` evaluates validity at another time; it defaults to the clock.

## Reading the result

| Field | Holds |
| --- | --- |
| `items` | `QualifiedKnowledge`: `artifact`, `applicability`, `freshness`, `retrieval` and per-item `warnings` |
| `excluded` | `Exclusion` entries with `artifact_id` and `reason` |
| `warnings` | Request-level warnings: missing context attributes, index synchronization problems |
| `retrieval_status` | What RetrievalLoom reported |

Always log or surface `excluded` and `warnings` while integrating. An empty
`items` with a non-empty `excluded` is a qualification decision, not a search
miss.

| `ExclusionReason` | Meaning | Action |
| --- | --- | --- |
| `unknown_applicability` | The context lacks an attribute a condition needs; the warning names it | Pass that attribute, or set `allow_unknown_applicability=True` deliberately |
| `not_applicable` | A condition contradicts the context | Expected: the knowledge is for another situation |
| `not_active` | Suspended, retired, superseded or never approved | Review it, or accept the exclusion |
| `temporally_invalid` | Expired, not yet valid or no longer valid | Reassess or supersede it |
| `not_fresh` | `require_fresh=True` and the artifact is stale or due | Run `temporal.reassess` |
| `consumer_policy` | Type, confidence, evidence or risk outside the policy | Adjust the policy or accept it |
| `stale_index` / `not_found` | The index lagged behind storage | Corrected automatically; see below |
| `scope_mismatch` | A record from another scope | Only possible with a repository that ignores scopes |

## Context and conditions

Knowledge carries `conditions` taken from the experiences it was learned from,
such as `error_code == 503` or `actor == "customer-42"`. Retrieval compares
them with `context`:

- every condition satisfied: applicable;
- any condition contradicted: `not_applicable`;
- an attribute missing: `unknown_applicability`, with a request warning.

Pass the same keys your experiences used in `context`, and `actor` for
knowledge learned from an `actor_ref`. Inspect an artifact's conditions with
`[c.describe() for c in artifact.conditions]`, or test a context without a
query using `lw.knowledge.applicability(ApplicabilityRequest(...))` from
`learnweave.knowledge`.

## Consumer policies

`ConsumerPolicy` narrows what one caller accepts: `knowledge_types`,
`min_confidence`, `min_evidence_strength`, `max_risk`, `require_fresh` and
`allow_unknown_applicability`. It can only remove items. It never makes
inactive knowledge retrievable.

## The index

RetrievalLoom holds a projection of active knowledge; the repository stays
authoritative. LearnWeave synchronizes the index on every change and checks
each result against storage, so a lagging index causes exclusions, never wrong
answers. With the default in-memory engine, each scope is re-indexed before
its first retrieval after a restart. Run
`lw.knowledge.reconcile_index(ReconcileIndexRequest(scope=scope))` from
`learnweave.consumption` after restoring a backup or when `warnings` report
synchronization failures. Pass your own persistent engine with
`Components(retrieval_engine=...)`; you then own its lifecycle.

The default engine is lexical, with no embedding model or reranker, so it
needs no model files. A query that shares no words with active knowledge finds
nothing, and `warnings` then includes `retrieval lexical_only`. For semantic
matching, pass an engine with an embedding model.

LearnWeave never searches by itself: there is no fallback search engine.

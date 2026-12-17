# Consumption and retrieval

Consumers, whether agents, assistants, applications or people, ask for knowledge
relevant to a situation. LearnWeave answers with knowledge that is relevant
**and** currently trustworthy for that situation.

## RetrievalLoom ranks, LearnWeave decides

[RetrievalLoom](https://retrievalloom.readthedocs.io/en/latest/) is the only
retrieval engine LearnWeave uses: it performs retrieval and ranking, and
LearnWeave has no search or ranking of its own and no fallback path.

![Retrieval qualification](../assets/diagrams/retrieval-qualification.png){ .diagram }

1. **Synchronize.** Active knowledge is kept in sync with a RetrievalLoom
   collection at its current version. Anything no longer active is removed.
2. **Search.** `knowledge.retrieve` sends the query to RetrievalLoom in the
   request's scope.
3. **Resolve.** Each hit is resolved against the authoritative ledger by
   artifact ID and version.
4. **Qualify.** A hit is kept only if it is active, the indexed version is the
   current version, it applies to the supplied context, it is temporally valid,
   and it satisfies the consumer policy.
5. **Return.** Qualified knowledge comes with its applicability, freshness,
   retrieval reference and warnings. Everything excluded is listed with a
   reason.

**Relevance is not truth.** A relevance score says a document matched the
query. It says nothing about whether the claim is valid, current or applicable.

## Stale index protection

The index is a projection, never the source of truth.

- A hit for knowledge that is now suspended, revoked, retired, expired or
  superseded is excluded (`not_active`), and the index is corrected.
- A hit at an older version is excluded (`stale_index`) and re-synchronized.
- A hit for knowledge that no longer exists is excluded (`not_found`) and
  removed from the index.
- After a restart, LearnWeave re-indexes a scope whose index is new before its
  first retrieval.
- `knowledge.reconcile_index`, or a `reconcile` learning run, re-synchronizes a
  scope explicitly.

A failed synchronization never changes the authoritative record. It is recorded,
retried, and reported as a warning.

## Consumer policy

`RetrieveKnowledgeRequest.policy` narrows what a consumer accepts:

| Setting | Effect |
| --- | --- |
| `knowledge_types` | Only these types. |
| `min_confidence`, `min_evidence_strength` | Floors for confidence and evidence strength. |
| `max_risk` | The highest risk level accepted. |
| `require_fresh` | Exclude knowledge that is stale or due for review. By default it is returned with a warning. |
| `allow_unknown_applicability` | Include knowledge whose conditions cannot be checked from the supplied context. By default it is excluded. |

Exclusion reasons are `not_found`, `stale_index`, `not_active`,
`scope_mismatch`, `not_applicable`, `unknown_applicability`,
`temporally_invalid`, `not_fresh` and `consumer_policy`.

Knowledge scoped to an actor, environment or other condition needs that
attribute in `context`. When it is missing, the knowledge is excluded as
`unknown_applicability`, and the result's `warnings` names the attributes the
context lacked, so an omitted `context={"actor": ...}` is visible without
inspecting `excluded`.

## Recording usage

When a consumer applies knowledge, `evaluation.record_usage` records whether it
helped. Usage feeds [operational effectiveness](../concepts/evidence.md#six-separate-signals)
and, when applied knowledge fails too often, triggers reassessment.

Each usage record belongs to the knowledge version that was current when it
was recorded. `evaluation.effectiveness`, `evaluation.evaluate` and the
reassessment trigger measure only the current version, so a revised claim is
never judged by how its predecessor performed. Pass
`EffectivenessRequest(version=...)` to report on an earlier version; its records
are kept.

## Configure retrieval

Retrieval and ranking belong to RetrievalLoom, including which retrieval
methods run, embedding models, rerankers and storage. By default LearnWeave
creates an in-memory RetrievalLoom engine, owns it, and closes it on shutdown.
That default engine is lexical: it has no embedding model or reranker, so it
never needs model files and matches knowledge by the words a query shares with
it. When a query finds nothing, the response carries a
`retrieval lexical_only` warning. For semantic matching, supply an engine with
an embedding model.

To choose models, methods or persistent storage, configure a RetrievalLoom
engine as described in the
[RetrievalLoom documentation](https://retrievalloom.readthedocs.io/en/latest/)
and pass it in:

```python
from learnweave import Components, LearnWeave
from retrievalloom import EngineSetup, RetrievalEngine

engine = RetrievalEngine(EngineSetup())  # configure retrieval here
async with LearnWeave(config, components=Components(retrieval_engine=engine)) as lw:
    ...
```

LearnWeave uses a supplied engine but never closes it; you own its lifecycle.
`examples/dense_retrieval.py` and `examples/local_model_pipeline.py` show
engines configured with local embedding, reranking and NLI models. Whatever
RetrievalLoom concludes about relevance, LearnWeave still qualifies every
result: a relevance or entailment judgement never validates knowledge.

LearnWeave never substitutes another retrieval method. If the engine cannot
run a requested method, the result is returned from the methods that did run,
and RetrievalLoom's warning, such as `retrieval method_unavailable: dense`, is
passed through in the response's `warnings` and `retrieval_status`. Treat it
as a configuration problem to fix, not as noise.
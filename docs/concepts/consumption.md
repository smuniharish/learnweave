# Consumption and retrieval

Consumers, whether agents, assistants, applications or people, ask for knowledge
relevant to a situation. LearnWeave answers with knowledge that is relevant
**and** currently trustworthy for that situation.

## RetrievalLoom ranks, LearnWeave decides

[RetrievalLoom](https://github.com/smuniharish/retrievalloom) is the only
retrieval engine LearnWeave uses. LearnWeave does not implement BM25, vector,
fuzzy, hybrid or reranking search of its own, and it has no fallback path.

![Retrieval qualification](../assets/diagrams/retrieval-qualification.png){ .diagram }

1. **Synchronize.** Active knowledge is written to a RetrievalLoom collection
   as one document per artifact, at its current version, with its claim,
   subject, conditions and steps as text. Anything no longer active is
   removed. LearnWeave tracks what it indexed, at which version and in which
   index instance.
2. **Search.** `knowledge.retrieve` sends the query to RetrievalLoom in the
   request's scope, asking for more candidates than `top_k` so that
   qualification can still fill the result.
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
- After a restart, LearnWeave detects that index state was recorded against a
  different index instance and re-indexes the scope before the first
  retrieval.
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

## Recording usage

When a consumer applies knowledge, `evaluation.record_usage` records whether it
helped. Usage feeds [operational effectiveness](../concepts/evidence.md#six-separate-signals)
and, when applied knowledge fails too often, triggers reassessment.

## Bring your own engine

By default LearnWeave creates an in-memory RetrievalLoom engine, owns it, and
closes it on shutdown. That engine runs RetrievalLoom's lexical methods and
leaves dense (embedding) retrieval off, because dense retrieval needs an
embedding model that LearnWeave cannot choose for you. It therefore produces
no `method_unavailable` warnings.

To use dense or hybrid retrieval, a persistent metadata store or a vector
database such as Qdrant, configure a RetrievalLoom `RetrievalEngine` with
RetrievalLoom's own components and pass it in:

```python
from learnweave import Components, LearnWeave
from retrievalloom import Components as RetrievalComponents, EngineSetup, RetrievalEngine

engine = RetrievalEngine(
    EngineSetup(components=RetrievalComponents(embedding=my_embedder, vector_store=my_store))
)
lw = LearnWeave(config, components=Components(retrieval_engine=engine))
```

RetrievalLoom does not include an embedding model: `my_embedder` implements
RetrievalLoom's `EmbeddingModelABC` for the model you choose. Without a
`vector_store`, RetrievalLoom stores vectors in an in-process Qdrant.
`examples/dense_retrieval.py` shows a complete embedder for a local
[bge-m3](https://huggingface.co/BAAI/bge-m3) ONNX model, using the
`onnxruntime` and `tokenizers` packages that RetrievalLoom already installs. A
reworded question that lexical retrieval misses then finds the right procedure.

Rerankers and NLI models are supplied the same way, as `reranker=` and `nli=`
components implementing RetrievalLoom's `RerankerABC` and `NLIABC`. NLI is off
by default and is enabled in RetrievalLoom's `EngineConfig`.
`examples/local_model_pipeline.py` wires a local bge-reranker-v2-m3
cross-encoder and an UltraBERT NLI model through `transformers`. NLI
judgements are relevance signals inside RetrievalLoom; they never validate
LearnWeave knowledge, which only governance and evidence assessment do.

See the [RetrievalLoom documentation](https://github.com/smuniharish/retrievalloom)
for the available stores, rerankers and NLI models. LearnWeave uses a supplied
engine but never closes it; you own its lifecycle.

LearnWeave never substitutes another retrieval method. If the engine cannot
run a requested method, for example dense retrieval without an embedder, the
result is still returned from the methods that did run, and RetrievalLoom's
warning, such as `retrieval method_unavailable: dense`, is passed through in the
response's `warnings` and `retrieval_status`. Treat it as a configuration
problem to fix, not as noise.

# Boundaries

LearnWeave decides what is known and whether it can be trusted. Finding
relevant knowledge is delegated to a system that owns that problem.

| Concern | Owner | LearnWeave's role |
| --- | --- | --- |
| Experiences, patterns, evidence, knowledge, governance, temporal state | LearnWeave | Authoritative owner |
| Indexing, search, ranking, embeddings, reranking | RetrievalLoom | Prepares documents, submits queries, qualifies results |
| Model inference | Any model endpoint | Requests drafts and explanations, validates them locally |
| Authorization of callers | The embedding application | Enforces scope and consults an access policy |

## RetrievalLoom: relevance is not truth

![Retrieval qualification](../assets/diagrams/retrieval-qualification.png){ .diagram }

LearnWeave has no retrieval of its own: no lexical scoring, vectors, fuzzy
matching, reranking or fallback path. Every query goes through RetrievalLoom's
public API, using one engine per LearnWeave instance. Each LearnWeave scope maps
to the RetrievalLoom index scope with the same tenant and namespace.

The index holds a derived projection: active artifacts, rendered as documents
whose identifier is the artifact identifier and whose source carries the
artifact version. It is never
read as state. Each hit is resolved against the authoritative record and kept
only if the identifier, version, status, scope, applicability, temporal
validity and consumer policy all agree. Disagreements are reported as
exclusions, and the index entry is repaired. A stale or lost index can
therefore make knowledge temporarily unfindable, but it can never make
suspended, revoked, expired or superseded knowledge usable.

## Model endpoints: advisory only

![Model boundary](../assets/diagrams/model-boundary.png){ .diagram }

A model can draft and explain, but every output is a proposal validated against
a schema and local rules. Its wording never becomes evidence, verification,
validation or activation. Untrusted text is quoted as data, never as
instructions.

## What LearnWeave is not

- **Not an agent runtime or workflow engine.** Learning runs are a fixed set of
  stages with retries and timeouts, not a general orchestration system.
- **Not a retrieval engine or vector store.** That is RetrievalLoom.
- **Not a skill generator or registry.** Governed knowledge is the product;
  applications decide what to build from it.
- **Not a training platform.** Learning here means evidence-backed knowledge,
  not model weights.

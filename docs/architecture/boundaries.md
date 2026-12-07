# Boundaries

LearnWeave decides what is known and whether it can be trusted. Finding
relevant knowledge and managing skills are delegated to systems that own those
problems.

| Concern | Owner | LearnWeave's role |
| --- | --- | --- |
| Experiences, patterns, evidence, knowledge, governance, temporal state | LearnWeave | Authoritative owner |
| Indexing, search, ranking, embeddings, reranking | RetrievalLoom | Prepares documents, submits queries, qualifies results |
| Skill generation, validation, registration, versioning, approval, publication, discovery, bundles | AGSkillManager | Decides eligibility, builds proposals, records confirmed state |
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

## AGSkillManager: LearnWeave proposes, AGSkillManager decides the lifecycle

![Skill promotion](../assets/diagrams/skill-promotion.png){ .diagram }

LearnWeave owns the question "should this knowledge become a skill?". It
evaluates eligibility, builds a neutral `SkillPromotionProposal`, applies
approval policy, and records the link between a knowledge version and a skill.
AGSkillManager owns the skill: its content, validation, registration, versions,
approval state and publication. LearnWeave uses only AGSkillManager's public
package API, through the `SkillGateway` port.

Two rules keep the boundary honest:

- **Only confirmed state is recorded.** A link's skill identifier, version and
  lifecycle come from AGSkillManager's response. If a call fails, the link is
  marked as failed and retried by reconciliation; it is never reported as done.
- **Knowledge changes are synchronized, not assumed.** When linked knowledge is
  suspended, revoked, superseded or changed, LearnWeave applies the configured
  policy through AGSkillManager and records the outcome. AGSkillManager's
  lifecycle has no "suspended" state, so a withdrawal either removes the skill
  or flags the link for attention, and the configuration chooses which.

Skill management is enabled by default but optional. AGSkillManager is an
optional extra that is imported only when a gateway operation runs, so
disabling the capability, or not installing it, never affects learning.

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
- **Not a skill generator or registry.** That is AGSkillManager.
- **Not a training platform.** Learning here means evidence-backed knowledge,
  not model weights.

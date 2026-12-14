# API reference

Generated from the docstrings of the supported API. Every entry is shown
under the import path applications use.

| Import from | Contents |
| --- | --- |
| `learnweave` | `LearnWeave`, `Components`, `LifecycleState`, `LearnWeaveConfig`, `Deployment`, `Scope` and every error |
| `learnweave.config` | Configuration models |
| `learnweave.errors` | `LearnWeaveError` and its subclasses |
| `learnweave.<responsibility>` | Requests, results and records of one responsibility, such as `learnweave.experiences` or `learnweave.skills` |
| `learnweave.core` | Shared types, the access policy and event sink contracts |
| `learnweave.repositories` | The storage contract and the built-in repositories |
| `learnweave.integrations` | The model provider contract |

| Page | Contents |
| --- | --- |
| [Facade](facade.md) | `LearnWeave`, `Components` and the operations each attribute exposes |
| [Configuration](config.md) | `LearnWeaveConfig` and its storage, detection, governance, temporal, retrieval, skills, model and limit settings |
| [Experiences](experiences.md) | Experiences, observations, outcomes and their requests |
| [Patterns](intelligence.md) | Patterns, discovery and the detector extension contract |
| [Knowledge and learning](knowledge.md) | `KnowledgeArtifact`, candidates, versions, synthesis and proposals |
| [Evidence](evidence.md) | Evidence records, assessments and claim confidence |
| [Governance](governance.md) | Review, lifecycle, supersession and audit |
| [Temporal](temporal.md) | Freshness, due reviews and reassessment |
| [Consumption](consumption.md) | Qualified retrieval and index reconciliation |
| [Evaluation](evaluation.md) | Usage, effectiveness and learning evaluation |
| [Skills](skills.md) | Eligibility, opportunities, proposals, skill links and the `SkillGateway` contract |
| [Orchestration](orchestration.md) | Learning runs and stages |
| [Core and storage](core.md) | Shared types, access policy, events and the storage contract |
| [Model providers](integrations.md) | The `ModelProvider` contract |
| [Errors](errors.md) | `LearnWeaveError` and its subclasses |

## Conventions

- Every public operation takes exactly one validated request object and is
  async. There are no synchronous wrappers.
- Requests, results and records are frozen Pydantic models. Unknown fields are
  rejected.
- Every request that touches data carries a `Scope`. An optional `principal`
  is passed to your access policy.

## Stability

| Tier | What it covers | Expectation |
| --- | --- | --- |
| Stable API | The `LearnWeave` facade and its operations, configuration, requests, results, records and errors | Changes are listed in the [changelog](../changelog.md) |
| Extension contracts | `Repository`, `PatternDetector` with `DetectionContext` and `PatternDraft`, `SkillGateway`, `ModelProvider`, `AccessPolicy` and `EventSink` | For advanced integrations; changes are listed in the changelog |
| Internal | Everything not shown in this reference: modules such as `learnweave.api` or `learnweave.namespaces`, the classes behind the facade attributes, the RetrievalLoom and AGSkillManager adapters, services, and any name starting with an underscore | May change in any release without notice |

There is no experimental API. LearnWeave is at `0.x`: minor releases may
contain breaking changes, which the changelog lists with migration notes.

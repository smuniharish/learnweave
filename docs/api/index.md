# API reference

Generated from the docstrings of the public API. The facade, the configuration
root, `Scope` and the errors are importable from the top-level `learnweave`
package. Request and result models are imported from their domain package,
such as `learnweave.experiences` or `learnweave.skills`. Each entry shows the
module where the object is defined.

| Page | Contents |
| --- | --- |
| [Facade](facade.md) | `LearnWeave`, `Components` and the namespaces it exposes |
| [Configuration](config.md) | `LearnWeaveConfig` and its storage, detection, governance, temporal, retrieval, skills, model and limit settings |
| [Experiences](experiences.md) | Experiences, observations, outcomes and their requests |
| [Patterns](intelligence.md) | Patterns, discovery and the detector extension point |
| [Knowledge and learning](knowledge.md) | `KnowledgeArtifact`, candidates, versions, synthesis and proposals |
| [Evidence](evidence.md) | Evidence records, assessments and claim confidence |
| [Governance](governance.md) | Review, lifecycle, supersession and audit |
| [Temporal](temporal.md) | Freshness, due reviews and reassessment |
| [Consumption](consumption.md) | Qualified retrieval and index reconciliation |
| [Evaluation](evaluation.md) | Usage, effectiveness and learning evaluation |
| [Skills](skills.md) | Eligibility, opportunities, proposals, skill links and `SkillGateway` |
| [Orchestration](orchestration.md) | Learning runs and stages |
| [Core and storage](core.md) | Shared types, access policy, events and repositories |
| [Integrations](integrations.md) | `ModelProvider` and the RetrievalLoom and AGSkillManager adapters |
| [Errors](errors.md) | `LearnWeaveError` and its subclasses |

## Conventions

- Every public operation takes exactly one validated request object and is
  async. There are no synchronous wrappers.
- Requests, results and records are frozen Pydantic models. Unknown fields are
  rejected.
- Every request that touches data carries a `Scope`. An optional `principal`
  is passed to your access policy.

## Stability

- The public API is everything listed in this reference. Names that start with
  an underscore, and modules not listed here, are private and may change at any
  time.
- LearnWeave is at `0.x`: minor releases may contain breaking changes, which
  are listed in the [changelog](../changelog.md).

# Configuration

`LearnWeaveConfig()` with no arguments is a working configuration: in-memory
storage, conservative governance and no model. Every section is an immutable, validated Pydantic
model. Use `config.evolve(...)`, or build a new one, to change it.

```python
from datetime import timedelta
from pathlib import Path

from learnweave import LearnWeaveConfig
from learnweave.config import (
    GovernanceConfig,
    GovernancePolicy,
    ModelConfig,
    StorageConfig,
)
from learnweave.core import RiskLevel
from learnweave.knowledge import KnowledgeType

config = LearnWeaveConfig(
    storage=StorageConfig(path=Path("var/learnweave.db")),
    governance=GovernanceConfig(
        policies=(
            GovernancePolicy(name="high-risk", min_risk=RiskLevel.HIGH, min_independent_sources=3),
            GovernancePolicy(
                name="preferences",
                knowledge_types=frozenset({KnowledgeType.PREFERENCE}),
                require_human_review=False,
                auto_activate=True,
            ),
            GovernancePolicy(name="default"),
        )
    ),
    model=ModelConfig.from_env(),  # None when the environment has no model settings
)
```

## Sections

| Section | Controls |
| --- | --- |
| `storage` | `path=None` keeps everything in memory; a path selects durable SQLite. See [Durable storage](../guides/storage.md). |
| `limits` | Concurrency, per-operation and per-run timeouts, the retry policy for external calls, and batch and run size bounds. |
| `detection` | Pattern thresholds: minimum support, independent sources, lift, anomaly sensitivity, which categories count as critical, and trend and sequence settings. |
| `governance` | An ordered tuple of `GovernancePolicy`. The first policy that selects an artifact applies. The last one is the fallback, so it must select everything: no `knowledge_types`, no `namespaces` and `min_risk` `low`. |
| `temporal` | One `TemporalProfile` (review interval, decay half-life) per volatility class, plus usage and drift thresholds that trigger reassessment. |
| `retrieval` | The RetrievalLoom collection name, how many extra candidates to request so that qualification can still fill `top_k`, and the `top_k` cap. |
| `model` | An optional chat-completions endpoint for model assistance. See [Connect a model endpoint](../guides/model-endpoint.md). |

## Governance policies

A policy selects artifacts by knowledge type, namespace and minimum risk. Empty
sets match everything. The defaults are:

| Policy | Selects | Evidence strength | Independent sources | Confidence | Human review |
| --- | --- | --- | --- | --- | --- |
| `high-risk` | risk `high` or `critical` | 0.6 | 3 | 0.6 | required |
| `default` | everything else | 0.5 | 2 | 0.5 | required |

`auto_activate=True` lets knowledge that meets the thresholds become active
without a person. Use it only for low-impact knowledge.
`suspend_on_critical_contradiction` suspends usable knowledge immediately when
contradicting evidence of `high` or `critical` severity is recorded against it.

## Temporal profiles

| Volatility | Review interval | Decay half-life |
| --- | --- | --- |
| `stable` | 180 days | 365 days |
| `moderate` | 30 days | 90 days |
| `volatile` | 7 days | 14 days |

The review interval and decay are independent of an explicit `expires_at` set
on the knowledge itself. See [Temporal intelligence](../concepts/temporal.md).

The full field reference is in the [API reference](../api/config.md).

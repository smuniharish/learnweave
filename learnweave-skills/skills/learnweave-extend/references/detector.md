# Writing a pattern detector

## Contents

- [The contract](#the-contract)
- [PatternDraft fields](#patterndraft-fields)
- [Statistics](#statistics)
- [From pattern to knowledge](#from-pattern-to-knowledge)
- [Testing](#testing)

## The contract

```python
from learnweave.intelligence import DetectionContext, PatternDetector, PatternDraft


class MyDetector(PatternDetector):
    name = "my-detector"  # part of every pattern's identity; never rename it

    def detect(self, context: DetectionContext) -> list[PatternDraft]: ...
```

`DetectionContext` holds:

| Attribute | Meaning |
| --- | --- |
| `views` | Current `ExperienceView`s of the scope, oldest first: `experience`, `observations`, `outcome`, `corrected_by` |
| `config` | `DetectionConfig` thresholds, such as `min_support` and `min_independent_sources` |
| `drift_threshold` | Rate change treated as drift |
| `discovery_support` | Smallest group worth reporting: `max(2, ceil(min_support / 2))` |

Rules every detector must follow:

- **Deterministic.** The same views give the same drafts in the same order.
  Iterate sorted keys; never use randomness, the clock or I/O.
- **Reference, don't copy.** Put experience IDs in `experience_ids` and
  `counter_experience_ids`. Pass every one: LearnWeave shows a bounded sample
  on the pattern but tracks all of them, so deleting any experience
  reassesses the pattern.
- **Associations, not causes.** Phrase the claim as what was observed
  ("were resolved in 19 of 20 runs") and leave `causal=False`.
- **Corrected experiences** are already replaced in `views`; deleted ones are
  absent. Don't keep state between calls.

## PatternDraft fields

| Field | Guidance |
| --- | --- |
| `signature` | Tuple of strings identifying the pattern across runs, such as `("queue", "billing")`. Changing it creates a new pattern |
| `type` | A `PatternType`, for example `SUCCESS`, `FAILURE`, `RECOVERY`, `CORRELATION` or `TREND` |
| `subject`, `claim`, `explanation` | Short subject, the observed claim, and how it was counted |
| `representation` | Structured JSON form of the claim |
| `conditions` | `Condition(attribute, ConditionOperator, value)` tuples; retrieval uses them to decide applicability |
| `support` | `SupportStatistics`, below |
| `stability` | `StabilityAssessment(early_rate, late_rate, drift, stable)`; `drift` is the absolute change, between 0 and 1 |
| `detection` | `Detection(detector=self.name, method=..., parameters={...})` |
| `knowledge_type` | The `KnowledgeType` to synthesize, or `None` for an informative pattern that should not become knowledge |
| `risk`, `volatility` | `RiskLevel` (default `LOW`) and `Volatility` (default `MODERATE`); higher risk selects stricter governance policies |
| `critical` | `True` only when very few occurrences are meaningful, such as a data-loss event |
| `first_observed`, `last_observed` | Timezone-aware times of the oldest and newest supporting experience |

## Statistics

`SupportStatistics` drives evidence strength:

| Field | Set it to |
| --- | --- |
| `sample_size`, `matches`, `rate` | The analysed group, how many matched, and `matches / sample_size` |
| `independent_sources`, `sources` | Distinct `provenance.source_id` values among the matches |
| `baseline_rate`, `baseline_size`, `lift` | A comparison group, when one exists |
| `verified_share` | Share of matches that were independently verified |
| `model_assisted_share`, `model_derived_share` | Share involving a model; these lower the evidence weight |
| `polarity` | `OutcomePolarity` from `learnweave.evidence`: whether a higher rate is beneficial or harmful |

Be honest here. Overstating `verified_share` or `independent_sources` gets
knowledge approved on evidence that doesn't exist.

## From pattern to knowledge

A draft becomes a pattern; a pattern with a `knowledge_type` that is accepted
for synthesis becomes candidate knowledge; governance then decides whether it
reaches review. A working detector whose knowledge stays `assessed` usually
has too few runs or sources for the default policy (evidence strength 0.5,
two independent sources). With the template's queue detector, 20 tickets from
three routers reached 0.47 and stayed `assessed`; from five routers, 0.52 and
review. Fix the data, or add a narrow `GovernancePolicy` with the owner's
agreement; never lower the fallback policy.

## Testing

Test through the public API, as `assets/test_detector.py` does: build a
`LearnWeave` with `Components(detectors=(MyDetector(),), clock=lambda: NOW)`,
ingest realistic experiences, call `lw.learning.run`, and assert on
`lw.patterns.list` and `lw.governance.review_queue`. Cover:

- a group that qualifies and one that doesn't;
- too little data producing nothing;
- the same history giving the same pattern IDs;
- a falling rate producing a valid draft with drift;
- retrieval in and outside the pattern's conditions.

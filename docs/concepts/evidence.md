# Evidence

Evidence is a separate record that supports or contradicts one or more
subjects, usually knowledge artifacts. LearnWeave never infers evidence from a
model explanation or a retrieval score.

## What evidence records

| Field | Purpose |
| --- | --- |
| `type` | `statistical_analysis`, `observation`, `measurement`, `experiment`, `human_review`, `documentation`, `external_report` or `usage_feedback`. |
| `relation` | `supports` or `contradicts`. Contradicting evidence is always kept. |
| `provenance`, `origin_sources` | Who supplied it and which underlying sources it derives from. Independence is counted over origin sources. |
| `source_credibility` | How far the source is trusted, from 0 to 1. |
| `verification` | `unverified`, `verified`, `disputed` or `rejected`. |
| `observed_at`, `context` | When the evidence was observed and under which conditions. |
| `reproducible`, `statistic` | Whether it was reproduced, and the sample and baseline counts behind a statistical claim. |
| `severity` | For contradictions: how serious the conflict is. `high` and `critical` contradictions can suspend knowledge. |
| `experience_refs` | Experiences the evidence was drawn from. |

Recording is idempotent: submitting the same input twice, including in
overlapping requests, stores one record with the first committed timestamp.

## Assessment

![Evidence dimensions](../assets/diagrams/evidence-dimensions.png){ .diagram }

`evidence.assess` weighs all evidence about a subject into an
`EvidenceAssessment`:

- **Strength** (0 to 1, graded `insufficient`, `weak`, `moderate`, `strong`).
  It grows with sample size and with the number of independent sources, and is
  scaled by credibility, verification and recency. Recency uses elapsed time,
  including across timezone offset changes. Strength shrinks in proportion to
  the weight of contradicting evidence.
- The components are reported individually: supporting and contradicting
  counts, independent sources, verified share, mean credibility, recency,
  reproducible share, contradiction share and critical contradictions.
- **Copies count once.** Records with the same relation, summary, statistic,
  trend, origin sources, context and observation instant are copies of one
  piece of evidence, even when the timestamps use different timezone offsets.
  Copies are merged rather than dropped, whoever forwarded them and whichever
  subjects they were recorded under. The latest verification decision applies;
  when decisions have the same recorded time, rejection takes precedence over
  dispute, and dispute over verification. The highest contradiction severity
  and the lowest credibility are kept. Distinct observations, for example the
  same summary from another origin, under other conditions or at another time,
  are never merged. Pattern analysis is identified by its system source and
  versioned record identifier, so it retains a separate identity for each version.
- **One canonical set.** Strength, independent sources, contradictions and
  claim confidence are all computed from the same merged records. The report
  from `evidence.assess` lists exactly those records in `evidence` and every
  other record in `excluded` with its reason: `duplicate` (with the record it
  was merged into), `rejected` or `withdrawn` (recorded before an experience
  it refers to was deleted).

## Comparisons with a baseline

Statistical evidence with a baseline population, and usage measured with
`evaluation.effectiveness`, are compared with a one-sided test: the confidence
is that the rate of observations consistent with the claim is *higher* than
the baseline, so a difference against the claim gives low confidence rather
than high.

Each statistic carries an `OutcomePolarity` that says what a higher rate
means: `beneficial` (a success rate), `harmful` (a failure rate) or `neutral`
(a measurement share). The `EffectDirection` reports what the comparison
shows for outcomes, not merely which number is larger:

| Credible difference at 95% | Beneficial | Harmful | Neutral |
| --- | --- | --- | --- |
| Rate higher than baseline | `improvement` | `deterioration` | `higher` |
| Rate lower than baseline | `deterioration` | `improvement` | `lower` |

So a failure rate of 70% against a baseline of 10% is a `deterioration`,
never an improvement. `no_difference` means the 95% interval of the
difference lies within five percentage points of zero, and
`insufficient_evidence` that the samples cannot tell. Statistics with
different polarities are never pooled into one direction: the result is
`incomparable`.

Each statistic is compared only with its own baseline. Several statistics are
combined as separate strata of one test rather than summed, so populations of
different sizes or baseline rates cannot reverse the conclusion. A statistic
without a baseline is never compared with another statistic's baseline: when
any comparison exists it is left out, and its observations are reported as
`uncompared_sample_size`. Only when no statistic has a baseline does the
confidence describe the observed rate itself, with no direction. Missing
baselines are never treated as zero or estimated.

## Six separate signals

| Signal | Answers | Where it lives |
| --- | --- | --- |
| Evidence strength | How well supported is this claim? | `artifact.evidence` |
| Claim confidence | How likely is the claim to be right, and how uncertain is that? | `artifact.confidence` |
| Validation status | Has governance accepted it? | `artifact.status` |
| Freshness | Is it due for review, stale or expired? | `temporal.freshness` |
| Applicability | Does it apply to this context? | `knowledge.applicability` |
| Operational effectiveness | Does it work when used? | `evaluation.effectiveness` |

They are never combined into one score, because each answers a different
question and each fails differently. Knowledge can be well supported but stale,
fresh but not applicable here, or validated but failing in use.

Recording new evidence triggers reassessment of the knowledge it concerns after
the evidence is stored. A pending marker commits with the evidence and prevents
affected knowledge from being retrieved, approved or activated until
reassessment succeeds. If reassessment fails or is interrupted, retry the same
request to finish it without storing a duplicate. If the affected population
exceeds `limits.max_reassessment_records`, raise the limit before retrying.
See [Temporal intelligence](temporal.md).

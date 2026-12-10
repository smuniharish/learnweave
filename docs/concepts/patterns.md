# Patterns

A pattern is a regularity that LearnWeave found across experiences, together
with the statistics that justify it. Patterns are the bridge between raw
experience and proposed knowledge.

## What detectors find

The built-in detectors are deterministic and explainable:

| Detector | Finds | Example |
| --- | --- | --- |
| Procedure | Step sequences that reliably handle, or reliably fail to handle, a goal in a context | "Backoff, then a health check, recovers HTTP 503 in payments" |
| Outcome association | Context conditions, or pairs of them, with unusual failure or success rates (lift over the baseline), and numeric correlations | "Runs on supplier B fail 3x more often" |
| Preference | Recurring stated preferences in feedback | "This user prefers summaries in bullet points" |
| Performance | Conditions under which a metric is consistently higher than elsewhere | "The approval step takes 4x longer than the others" |
| Trend | Metrics that change steadily over time: a least-squares slope whose 95% interval excludes zero and whose sign survives leaving out any one measurement | "Weekly defect rate is rising" |
| Temporal | Time-of-day windows (UTC) with unusually high failure rates | "Failures cluster between 02:00 and 04:00" |
| Anomaly | Metric values far from the median (robust z-score) | "This reading is far outside the usual range" |
| Critical event | Failures in critical categories, from a single occurrence | "One safety incident on line 3" |

Pattern types cover frequency, trend, sequence, correlation, behavioral,
success, failure, recovery, performance, anomaly, temporal, constraint and
composite. You can add your own detector by implementing `PatternDetector` and
passing it in `Components(detectors=...)`.

## No universal threshold

LearnWeave does not apply one minimum occurrence count. A success procedure
needs repeated support from independent sources, set in `DetectionConfig`. A
critical failure or safety event is meaningful the first time it happens.

## Identity, versions and lifecycle

![Pattern lifecycle](../assets/diagrams/pattern-lifecycle.png){ .diagram }

A pattern has a stable identity derived from what it is about, for example the
detector, context and steps. Each time discovery finds different statistics, a
new immutable version is written. Each version keeps:

- Source experience references, never copies of the experiences.
- The detection method and its parameters.
- Support statistics: sample size, independent sources, success rate and lift,
  plus how much of the support came from a model and how much was
  independently verified. A trend instead carries its fit: slope, standard
  error, confidence interval, goodness of fit and robustness. Its confidence
  is a t-test on the slope; a trend has no "successes".
- Applicability conditions over context.
- First-seen and last-seen times.
- A stability assessment that compares it with the previous version, and the
  drift between them.

A historical run retires patterns whose support has disappeared; their history
stays queryable.

## Derived evidence and verification

Each pattern version records its statistics as derived analysis evidence. That
evidence counts as verified only when every supporting experience was
established independently and without a model:

- a person evaluated the outcome;
- a system other than the one that reported the experience measured it; or
- a direct observation was verified.

An outcome an agent reports about its own run is a claim, not a verification.
Content a model produced or extracted never counts, whatever its evaluation
method, and a pattern supported mostly by such content stays `analyzed`. A low
share of model involvement is not proof of verification.

## Correlation is not causation

A pattern says "these things occur together", not "this causes that". Every
pattern carries caveats such as small samples, few independent sources or
observational data. Those caveats travel with the knowledge synthesized from
it. `patterns.explain` returns a plain-language explanation; a configured model
may write the prose, but the deterministic caveats are always kept.

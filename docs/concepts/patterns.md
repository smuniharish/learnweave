# Patterns

A pattern is a regularity that LearnWeave found across experiences, together
with the statistics that justify it. Patterns are the bridge between raw
experience and proposed knowledge.

## What detectors find

The built-in detectors are deterministic and explainable:

| Detector | Finds | Example |
| --- | --- | --- |
| Procedure | Step sequences that reliably handle, or reliably fail to handle, a goal in a context | "Backoff, then a health check, recovers HTTP 503 in payments" |
| Outcome association | Context conditions, or pairs of them, with unusual failure or success rates compared with the rest, and numeric correlations | "Runs on supplier B fail 3x more often" |
| Preference | Recurring stated preferences in feedback | "This user prefers summaries in bullet points" |
| Performance | Conditions under which a metric is consistently higher than elsewhere | "The approval step takes 4x longer than the others" |
| Trend | Metrics that change steadily over time, robust to any single measurement | "Weekly defect rate is rising" |
| Temporal | Time-of-day windows (UTC) with unusually high failure rates | "Failures cluster between 02:00 and 04:00" |
| Anomaly | Metric values far outside their usual range | "This reading is far outside the usual range" |
| Critical event | Failures in critical categories, from a single occurrence | "One safety incident on line 3" |

Pattern types cover frequency, trend, sequence, correlation, behavioral,
success, failure, recovery, performance, anomaly, temporal, constraint and
composite. Each pattern states whether it describes a beneficial outcome (a
success rate), a harmful one (a failure rate) or a neutral measurement, so
its evidence is never read in the wrong direction. The statistical methods
behind each detector may be refined between releases; the categories, the
statistics a pattern reports and its caveats are the contract.

## Your own detectors

Implement `PatternDetector` and pass it in `Components(detectors=...)`. A
detector receives a `DetectionContext` holding the current experiences of one
scope, oldest first, with their observations and outcomes, and the detection
thresholds. It returns `PatternDraft` objects describing what it found and the
statistics that support it. LearnWeave assigns identities, versions, evidence
and lifecycle, so a detector never writes state. A detector must be
deterministic for the same input, reference experiences instead of copying
them, and never claim causation.

## No universal threshold

LearnWeave does not apply one minimum occurrence count. A success procedure
needs repeated support from independent sources, set in `DetectionConfig`. A
critical failure or safety event is meaningful the first time it happens.

## Identity, versions and lifecycle

![Pattern lifecycle](../assets/diagrams/pattern-lifecycle.png){ .diagram }

A pattern has a stable identity derived from what it is about, for example the
detector, context and steps. Each time discovery finds different statistics, a
new immutable version is written. Each version keeps:

- A bounded set of supporting and contradicting experience references, never
  copies of the experiences. The full dependency index belongs to the
  current version.
- The detection method and its parameters.
- Support statistics: sample size, independent sources, success rate and lift,
  plus how much of the support came from a model and how much was
  independently verified. A trend instead carries its fit: slope, confidence
  interval, goodness of fit and robustness; a trend has no "successes".
- Applicability conditions over context.
- First-seen and last-seen times.
- A stability assessment that compares it with the previous version, and the
  drift between them.

When a newer version replaces a pattern version, the older one becomes
`superseded` and stays queryable as history.

A historical run that reads the complete history retires patterns whose
support has disappeared; their history stays queryable. When the history is
larger than `limits.max_records_per_run`, discovery detects the overflow using
bounded pages and returns `DiscoveryResult.complete=False` without creating,
revising or retiring patterns. Raise the limit for full-history analysis. A
complete explicit time window can be analysed on its own, but it cannot settle
a pattern awaiting reassessment of the full history.

The paging cursor has deterministic time and identifier ordering, but a
multi-page analysis is not a database snapshot. Quiesce changes to source
records during a historical run when a reproducible population is required.

A pattern whose supporting, contradicting or comparison experience was
deleted is recomputed from the complete surviving history. Comparison
experiences affect the statistics without necessarily supporting or
contradicting the claim. For older patterns missing those links, correction
and deletion conservatively reassess possible dependencies. If the history is
too large to reassess, the pattern is `pending_reassessment`: it keeps its
content but cannot be used for synthesis until a complete reassessment settles it. See
[Retention and deletion](../guides/storage.md#retention-and-deletion).

Correcting an experience or its canonical outcome, or superseding an
observation's verification, marks the dependent patterns pending in the same
transaction. Run full-history discovery and synthesis (for example, a
historical learning run) to rebuild them from the current sources. Retrieval
and approval reject artifacts whose source pattern is no longer eligible or
whose source version has since changed.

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

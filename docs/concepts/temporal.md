# Temporal intelligence

Tools, models, APIs, suppliers, processes and equipment change. Knowledge that
was right last quarter may be wrong today, or it may still be right but nobody
has checked. LearnWeave models time explicitly and keeps re-checking.

## Bitemporal fields

| Field | Meaning |
| --- | --- |
| `valid_from`, `valid_until` | When the claim holds in the world. |
| `recorded_at` | When this version was written. With immutable versions, this gives "what did we believe on date X" through `knowledge.as_of`. |
| `last_validated_at` | When the claim was last confirmed by validation or newer evidence. |
| `review_after` | When a scheduled review becomes due: `last_validated_at` plus the review interval of the volatility profile. |
| `expires_at` | An explicit hard end, set by the author or an external constraint. |

These are independent. There is no universal TTL.

## Freshness

`temporal.freshness` evaluates a version at a point in time:

| State | When |
| --- | --- |
| `expired` | Past `expires_at`. |
| `not_yet_valid` / `no_longer_valid` | Outside `valid_from` to `valid_until`. |
| `stale` | Its decay weight, a half-life since last validation set by volatility, has fallen below one half. |
| `review_due` | Past `review_after`. |
| `fresh` | None of the above. |

The assessment also reports the decay weight and the age of the newest evidence.
**Stale does not mean false, and fresh does not mean true.** Freshness is one
signal among six (see [Evidence](evidence.md)).

## Reassessment

![Temporal reassessment](../assets/diagrams/temporal-reassessment.png){ .diagram }

Reassessment can be triggered by:

| Trigger | Source |
| --- | --- |
| `time` | A `temporal_review` learning run picks up everything in `temporal.due`. |
| `evidence` | Recording evidence about knowledge, or a source pattern being retired or superseded. |
| `change` | `temporal.reassess` with `changes`, such as `{"api_version": "v3"}`. Knowledge that depends on a changed attribute needs review. |
| `drift` | A source pattern's success rate moved by more than `drift_threshold`. |
| `usage` | Recorded usage fails at or above `usage_failure_threshold` once there are enough samples. |
| `policy` | A `reassessment` learning run re-checks everything in a scope. |
| `external_event`, `human` | Your systems or a person call `temporal.reassess`. |

Each reassessment records a `Reassessment` with the trigger, decision, reasons,
freshness, and the versions and statuses before and after:

| Decision | Effect |
| --- | --- |
| `confirmed` | Newer evidence still meets policy; validation is renewed and the next review rescheduled. |
| `evidence_updated` | The evidence behind the knowledge changed (new, contradicting or re-verified records) but still meets policy, or the knowledge is in review or suspended. A new version records the current assessment without renewing validation or changing status. |
| `review_due` | No recent confirmation. Low and medium risk knowledge stays usable with a warning. |
| `review_required` | Evidence no longer meets policy, a dependency changed, drift was detected, or high-risk knowledge went unconfirmed: back to `pending_review`. |
| `suspended` | A critical contradiction. |
| `expired` | Past its expiry or validity window: retired. |
| `rerouted` | Knowledge still in review moved within the review workflow. |
| `unchanged`, `skipped` | Nothing to do, or a terminal state. |

Changes always produce a **new version**. The previous claim, its evidence and
its status remain in history. A new version is not automatically a better one:
it goes through the same governance as the first.

Time alone does not produce a new version. Evidence strength includes a
recency weight that decays, but reassessment compares what the evidence
*is*: the records, their sources, sample sizes and verification. Ageing is
reported through freshness and `review_due` instead, so the history only
grows when something actually happened.

## Declaring dependencies

Change-triggered reassessment needs to know what knowledge depends on.
Proposals declare `dependencies` directly. For learned knowledge, the
reviewer declares them when approving it with `ReviewKnowledgeRequest(...,
dependencies={"api_version": "v2"})`, because the person validating a claim is
the one who knows which environment it was validated in.

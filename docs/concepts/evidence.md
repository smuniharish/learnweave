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

Recording is idempotent: the same content fingerprint is stored once.

## Assessment

![Evidence dimensions](../assets/diagrams/evidence-dimensions.png){ .diagram }

`evidence.assess` weighs all evidence about a subject into an
`EvidenceAssessment`:

- **Strength** (0 to 1, graded `insufficient`, `weak`, `moderate`, `strong`).
  It grows with sample size and with the number of independent sources, and is
  scaled by credibility, verification and recency. It shrinks in proportion to
  the weight of contradicting evidence.
- The components are reported individually: supporting and contradicting
  counts, independent sources, verified share, mean credibility, recency,
  reproducible share, contradiction share and critical contradictions.
- **Duplicates are ignored.** Ten copies of the same report from the same
  origin count once, and `duplicates_ignored` says how many were dropped.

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

Recording new evidence triggers reassessment of the knowledge it concerns; see
[Temporal intelligence](temporal.md).

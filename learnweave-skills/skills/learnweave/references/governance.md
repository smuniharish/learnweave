# Governance and review

Knowledge is only retrieved once it is `active`. Governance decides how it gets
there.

## Contents

- [The path to active](#the-path-to-active)
- [Why the review queue is empty](#why-the-review-queue-is-empty)
- [Policies](#policies)
- [Preferences from people](#preferences-from-people)
- [After activation](#after-activation)

## The path to active

```text
candidate -> assessed -> pending_review -> active
                 |              |
                 |              +-> rejected (review REJECT) / back to assessed (RETURN)
                 +-> stays assessed while the evidence is below the policy
```

A learning run discovers patterns, assesses their evidence and synthesizes
knowledge. The first `GovernancePolicy` that selects the artifact decides:

- evidence strength, independent sources and confidence below the policy's
  minimums keep it `assessed`, with `status_reason` naming the shortfall;
- meeting them with `require_human_review=True` (the default) moves it to
  `pending_review`, which is what `governance.review_queue` lists;
- `auto_activate=True` activates it without a person. Use that only for
  low-impact knowledge.

`governance.review` with `ReviewDecision.APPROVE` re-checks the evidence and
activates the artifact (`activate=True` by default). The reviewer must be a
person: the access policy's `identify` must report the principal as
`SourceKind.HUMAN`. `AllowAllPolicy` treats every named principal as human;
`ScopedAccessPolicy` uses the grant's `principal_kind`.

## Why the review queue is empty

List everything and read the reasons before changing any setting:

```python
from learnweave.knowledge import ListKnowledgeRequest

for artifact in await lw.knowledge.list(ListKnowledgeRequest(scope=scope)):
    print(artifact.status.value, artifact.status_reason, artifact.evidence.strength)
```

| What you see | Cause | Fix |
| --- | --- | --- |
| No artifacts at all | No pattern met `DetectionConfig.min_support` (5) and `min_independent_sources` (2), or outcomes are missing | Ingest more experiences, from more than one `provenance.source_id`, with outcomes |
| `assessed`, evidence below 0.5 | Few runs, few sources, or nothing verified | More independent evidence; verified observations count more |
| `assessed`, too few independent sources | Every experience came from one `source_id` | Record the real reporter per experience |
| `pending_review` but not listed | A different `scope` | Query the scope the experiences were ingested in |

Evidence strength rises with sample size, independent sources and the share
of verified observations. For example, with the queue detector from the
`learnweave-extend` template and default settings, 20 routed tickets from three
routers reached an evidence strength of 0.47 and stayed `assessed`; the same 20
from five routers reached 0.52 and went to review.

## Policies

`GovernanceConfig(policies=(...))` is an ordered tuple. The first policy whose
`knowledge_types`, `namespaces` and `min_risk` select the artifact applies.
The last policy is the fallback and must select everything.

```python
from learnweave.config import GovernanceConfig, GovernancePolicy
from learnweave.core import RiskLevel
from learnweave.knowledge import KnowledgeType

governance = GovernanceConfig(
    policies=(
        GovernancePolicy(name="high-risk", min_risk=RiskLevel.HIGH, min_independent_sources=3),
        GovernancePolicy(
            name="preferences",
            knowledge_types=frozenset({KnowledgeType.PREFERENCE}),
            min_evidence_strength=0.3,
        ),
        GovernancePolicy(name="default"),
    )
)
```

Defaults: `min_evidence_strength=0.5`, `min_independent_sources=2`,
`min_confidence=0.5`, `require_human_review=True`, `auto_activate=False`.
Lower a threshold only in a dedicated policy for a knowledge type the owner
agrees is low impact, and keep human review on.

## Preferences from people

Preference knowledge comes from feedback experiences whose observations state
a preference (`ObservationCategory.FEEDBACK` with
`values={"preference": ...}`) and carry an `actor_ref`. The resulting
knowledge is conditioned on `actor`, so retrieval needs
`context={"actor": ...}`.

A person is the authority on their own preference: record their statement
with `verification=VerificationStatus.VERIFIED`. Unverified statements give
weak evidence and usually stay `assessed` under the default policy. Either
verify them, collect more of them, or add a `preferences` policy as above.

## After activation

- `governance.change(ChangeLifecycleRequest(action=LifecycleAction.SUSPEND, ...))`
  suspends, `RETIRE` retires and `REVOKE` revokes; each needs the current
  `expected_version`.
- `governance.supersede` replaces one artifact with another.
- `temporal.due` lists knowledge due for review; `temporal.reassess` re-checks
  it against current evidence.
- Contradicting evidence of `high` or `critical` severity suspends knowledge
  immediately when the policy has `suspend_on_critical_contradiction`.
- `governance.audit_trail` returns every recorded change.

# Governance

Governance decides what becomes authoritative, and records why.

## Assessment against policy

When a candidate is synthesized, or evidence changes, LearnWeave selects the
first `GovernancePolicy` that matches the artifact's knowledge type, namespace
and risk. It then checks the evidence strength, the number of independent
sources and the claim confidence against that policy:

- **Thresholds not met:** the artifact stays `assessed`, with the unmet
  requirements in its status reason.
- **Thresholds met and review required:** the artifact moves to
  `pending_review` and appears in `governance.review_queue`.
- **Thresholds met and `auto_activate`:** the artifact is validated and
  activated without a person. Use this only for low-impact knowledge.

### A policy for stated preferences

The default policy expects corroborated evidence: a strength of at least 0.5
from two or more independent sources. Stated preferences rarely get there. Five
consistent statements arriving through three channels reach about 0.29, or 0.36
when each is recorded as `verified`, so the knowledge stays `assessed` with the
shortfall in its status reason.

Give preferences their own policy instead of lowering the default for every
knowledge type. Policies are matched in order and the last one must match
everything, so put it first:

```python
from learnweave import LearnWeaveConfig
from learnweave.config import GovernanceConfig, GovernancePolicy
from learnweave.knowledge import KnowledgeType

config = LearnWeaveConfig(
    governance=GovernanceConfig(
        policies=(
            GovernancePolicy(
                name="preferences",
                knowledge_types=frozenset({KnowledgeType.PREFERENCE}),
                min_evidence_strength=0.3,
            ),
            *GovernanceConfig().policies,
        )
    )
)
```

Review stays required. Record a first-person statement as `verified`, as the
[user preference example](../examples/index.md) does: the person stating a
preference is its authoritative source, and verification adds evidence
strength. Preferences reported through a single source do not form a pattern at
all, because pattern detection separately requires two independent sources
(`DetectionConfig.min_independent_sources`).

## Human review

`governance.review` applies one decision:

| Decision | Effect |
| --- | --- |
| `approve` | Re-checks the current evidence against policy, then `validated` and `active`. With `activate=False` it stops at `validated`. |
| `reject` | `rejected`, which is terminal. |
| `return` | Back to `assessed` for more evidence. |

Critical contradictions block approval, activation and automatic routing into
use when the matched policy enables that safeguard. Explicit activation
re-checks the evidence even if a reviewer approved it earlier.

Every review gives a reason and passes the `expected_version` it was based on.
A decision about an outdated version is refused with `ConflictError`, so a
reviewer never approves something they did not see. Approval and activation
commit together, so knowledge is never left approved but half activated.

### Who the reviewer is

The reviewer is the request `principal`, never a name in the request body. The
access policy must authorize `govern` for the scope **and** identify the
principal as a human through `AccessPolicy.identify`. Agents, automations and
models are refused, as is a principal the policy cannot identify. The
authenticated principal is what the audit trail and the `changed_by` of the new
version record.

```mermaid
flowchart LR
    R[ReviewKnowledgeRequest<br/>principal] --> A{authorize govern?}
    A -- no --> D1[AccessDeniedError]
    A -- yes --> I{identify:<br/>human?}
    I -- no / unknown --> D2[AccessDeniedError]
    I -- yes --> V{expected_version<br/>current?}
    V -- no --> C[ConflictError]
    V -- yes --> P{evidence still<br/>meets policy?}
    P -- no --> G[GovernanceError]
    P -- yes --> W[approved + activated<br/>one commit, audited as principal]
```

`governance.change` and `governance.supersede` take an optional `actor`. When a
principal is present the actor defaults to it and any different actor is refused,
so the audit trail cannot attribute a change to someone else.

`principal` and `actor` are different things. Every request has a `principal`:
the identity your access policy authenticated, which decides what the caller may
do. `actor` is only the name written to the audit trail, and it exists only
where a request can be made without a principal, such as a scheduled learning
run. Review and usage reports take no `actor` because they must be attributed
to the authenticated caller.

Review applies to knowledge pending review. Approving knowledge that is already
active raises `GovernanceError`, and repeating a decision after the knowledge
moved on raises `ConflictError` because `expected_version` is stale. Read the
current version with `knowledge.get` before deciding what to do next.

`governance.review_summary` gives the reviewer the claim, evidence, caveats and
concerns. A model may write the prose of the summary, but the summary never
changes the status.

## Lifecycle actions

`governance.change` applies `activate`, `suspend`, `reactivate`, `retire` or
`revoke`. Reactivation re-checks the evidence and refuses knowledge with
critical contradictions. `governance.supersede` marks active or suspended
knowledge as superseded by a validated or active replacement and links the two.
Both artifacts, their versions and their audit events commit in one transaction
against the versions that were read, so a failure or a concurrent change never
leaves a one-sided link. Repeating a completed supersession returns the same
result; superseding already superseded knowledge with a different replacement,
a replacement that already replaces something else, or a replacement that would
form a cycle are refused with `GovernanceError`.
An action that is not permitted from the current status raises
`GovernanceError`. The ledger additionally refuses any transition outside the
lifecycle with `InvalidTransitionError`.

## Automatic protection

With `suspend_on_critical_contradiction` (the default), usable knowledge is
suspended as soon as contradicting evidence of high or critical severity is
recorded. Suspension removes it from retrieval.

## Audit

Every transition, review, reassessment and learning run writes an
`AuditEvent` with actor, action, subject and safe details.
`governance.audit_trail` returns them in order. Together with the immutable
knowledge versions, the audit trail answers "who decided what, when, and on
which evidence".

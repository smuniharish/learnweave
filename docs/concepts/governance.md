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

## Human review

`governance.review` applies one decision:

| Decision | Effect |
| --- | --- |
| `approve` | Re-checks the current evidence against policy, then `validated` and `active`. With `activate=False` it stops at `validated`. |
| `reject` | `rejected`, which is terminal. |
| `return` | Back to `assessed` for more evidence. |

Every review names a reviewer and a reason, and passes the `expected_version`
it was based on. A decision about an outdated version is refused with
`ConflictError`, so a reviewer never approves something they did not see.

`governance.review_summary` gives the reviewer the claim, evidence, caveats and
concerns. A model may write the prose of the summary, but the summary never
changes the status.

## Lifecycle actions

`governance.change` applies `activate`, `suspend`, `reactivate`, `retire` or
`revoke`. Reactivation re-checks the evidence and refuses knowledge with
critical contradictions. `governance.supersede` marks active or suspended
knowledge as superseded by a validated or active replacement and links the two.
An action that is not permitted from the current status raises
`GovernanceError`. The ledger additionally refuses any transition outside the
lifecycle with `InvalidTransitionError`.

## Automatic protection

With `suspend_on_critical_contradiction` (the default), usable knowledge is
suspended as soon as contradicting evidence of high or critical severity is
recorded. Suspension removes it from retrieval and, when it was promoted, starts
skill synchronization.

## Audit

Every transition, review, reassessment, promotion and synchronization writes an
`AuditEvent` with actor, action, subject and safe details.
`governance.audit_trail` returns them in order. Together with the immutable
knowledge versions, the audit trail answers "who decided what, when, and on
which evidence".

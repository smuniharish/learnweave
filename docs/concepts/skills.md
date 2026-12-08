# Skills

Some knowledge is more than a fact: it is a validated, repeatable procedure
that an agent could run as a capability. LearnWeave decides **whether** such
knowledge should become a skill. [AGSkillManager](https://github.com/smuniharish/agskillmanager)
owns the skill itself: generation, validation, registration, versioning,
approval, publication, discovery and loading.

![Skill promotion](../assets/diagrams/skill-promotion.png){ .diagram }

## Not every piece of knowledge is a skill

| Knowledge | Skill? |
| --- | --- |
| A validated database recovery procedure | Possibly |
| A reliable HTTP 503 recovery procedure | Possibly |
| A reusable deployment procedure | Possibly |
| "Tool A is unreliable" | No: tool knowledge |
| A user preference | No: preference knowledge |
| A recurring process bottleneck | No: operational knowledge |

## Eligibility

`skills.eligibility` checks the current version of knowledge and returns every
satisfied and unmet requirement:

- It is `active`.
- Its type can describe a capability: `procedural`, `strategic` or
  `coordination`.
- It has reusable steps and explicit applicability conditions.
- Its evidence strength meets `min_evidence_strength`.
- It was repeated: at least `min_support` observations from two or more
  independent sources.
- It has no contradicting knowledge and no critical contradicting evidence.
- It is temporally usable.
- Its recorded success rate, and its operational success rate when there is
  enough usage, meet `min_success_rate`.

High or critical risk knowledge, and knowledge worded by a model, always needs
a person to approve the proposal.

## From opportunity to skill

1. **Opportunity.** Whenever knowledge becomes active, LearnWeave records one
   opportunity per knowledge version: `open` when eligible, `ineligible`
   otherwise. `skills.identify` and `skills.opportunities` expose them.
2. **Proposal.** `skills.propose` builds a `SkillPromotionProposal` from the
   current version: name, purpose, description, required capabilities,
   preconditions, steps, postconditions, inputs, outputs, safety constraints,
   validity, reassessment requirements, rationale and supporting evidence. It
   has a deterministic idempotency key, so proposing twice returns the same
   proposal.
3. **Approval.** With `require_proposal_approval` (the default), a person calls
   `skills.decide`. Otherwise eligible proposals are approved by policy, unless
   the eligibility says a person is required.
4. **Promotion.** `skills.promote` re-checks that the knowledge has not changed,
   then asks AGSkillManager to generate, register and publish the skill through
   its public API. LearnWeave records a `SkillLink` with AGSkillManager's skill
   ID, version, lifecycle state, publication and validation results,
   synchronization state and time.

With `auto_promote=True`, learning runs perform steps 1 to 4 for eligible
knowledge, but proposals that need a person still wait for one.

## Keeping skills consistent with knowledge

When linked knowledge is suspended, retired, revoked or superseded, LearnWeave
applies `on_knowledge_withdrawn`:

- `remove` (default): ask AGSkillManager to remove the skill. The link becomes
  `synced` with the removal recorded only after AGSkillManager confirms it.
- `flag`: mark the link `flagged` for a person; the skill is untouched.

Knowledge that goes back to review flags the link for a person. A new active
version that changes the claim or steps marks the link `outdated` until a new
proposal is promoted. A new version with the same content simply moves the link
forward. Open proposals for a version that is no longer current are withdrawn.
A failed AGSkillManager call leaves the link `failed` with the error type and
the action still pending; it never undoes stored knowledge.
`skills.reconcile`, or a `skills` or `reconcile` learning run, retries
outstanding actions, applies missed withdrawals, and verifies that linked skills
still exist.

LearnWeave never claims a skill was removed, approved or published unless
AGSkillManager confirmed it. Retrying a registration whose reply was lost
first looks the skill up in AGSkillManager, so a retry never registers the
same proposal twice.

## Supported versions

LearnWeave supports AGSkillManager 3.x, installed with the `skills` extra.
Skills are enabled whenever AGSkillManager is installed. If the installed
version has a different major version, enabling skills fails at startup with
`OptionalDependencyError` naming the installed version, rather than failing
later in the middle of a promotion. LearnWeave never falls back to a skill
implementation of its own.

## Turning skills off

See [Disable or extend skills](../guides/skills.md).

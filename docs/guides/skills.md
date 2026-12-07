# Disable or extend skills

## Disable skill management

```python
from learnweave import LearnWeaveConfig
from learnweave.config import SkillsConfig

config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
```

With skill management disabled:

- AGSkillManager is never imported or initialized, so the `skills` extra is not
  needed.
- `skills.propose`, `skills.decide`, `skills.promote` and `skills.reconcile`
  raise `SkillManagementDisabledError`.
- Learning, evidence, governance, temporal reassessment and retrieval are
  unaffected, and learning runs skip their skill stages.
- With `retain_opportunities_when_disabled=True` (the default), opportunities
  are still recorded as knowledge becomes active, so you can promote them after
  enabling the capability. Set it to `False` to stop tracking them too.

`skills.status` reports `enabled`, `available` (whether a gateway can be used),
`auto_promote` and `require_proposal_approval` without importing AGSkillManager.

## Configure AGSkillManager

By default LearnWeave creates an AGSkillManager `SkillManager` on first use,
storing skills under `skills_directory` (a temporary directory when unset, which
suits tests only). For production, set a persistent directory:

```python
from pathlib import Path

config = LearnWeaveConfig(skills=SkillsConfig(skills_directory=Path("var/skills")))
```

To use a `SkillManager` you configured yourself, with your own sources, storage
or generators, pass it in, and LearnWeave will use it without closing it:

```python
from learnweave import Components, LearnWeave

async with LearnWeave(config, components=Components(skill_manager=manager)) as lw:
    ...
```

## Automatic promotion

`auto_promote=True` makes `incremental`, `historical`, `reassessment` and
`skills` learning runs propose eligible knowledge and promote proposals that policy approves.
Keep `require_proposal_approval=True` unless low-risk procedures may be
published without a person. High-risk and model-worded proposals always wait
for one.

## Route promotion elsewhere

AGSkillManager is the official skill backend. The integration boundary is
`learnweave.skills.SkillGateway`, with `register`, `approve`, `reject`, `find`
and `remove`, plus optional `start` and `close`. A gateway receives a
`SkillPromotionProposal` and returns a `SkillState` with the confirmed skill
identity, version and lifecycle. Pass one with
`Components(skill_gateway=...)`. This is also how the test suite exercises
failure handling without AGSkillManager.

A gateway must only report states that its backend confirmed. LearnWeave
records exactly what the gateway returns.

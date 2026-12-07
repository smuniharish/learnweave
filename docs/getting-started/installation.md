# Installation

LearnWeave supports Python 3.12, 3.13 and 3.14.

=== "uv"

    ```bash
    uv add learnweave            # core
    uv add "learnweave[skills]"  # with AGSkillManager skill promotion
    ```

=== "pip"

    ```bash
    pip install learnweave
    pip install "learnweave[skills]"
    ```

!!! note "Release status"
    LearnWeave `0.1.0` is under development and has not been published to PyPI
    yet. Until it is, install from a local checkout with `uv pip install .` or
    `uv pip install ".[skills]"`.

## What gets installed

| Package | Why |
| --- | --- |
| `pydantic` | Every request, record and configuration is a validated, immutable model. |
| `retrievalloom` | The only retrieval engine LearnWeave uses. |
| `httpx` | The model endpoint adapter. It makes no calls unless a model is configured. |
| `agskillmanager` (`skills` extra) | The skill lifecycle. Imported only when a skill operation needs it. |

Storage uses the standard library's `sqlite3`; no database server is needed.

## Skill management and the `skills` extra

Skill management is enabled by default, but AGSkillManager is loaded lazily.
Without the extra installed, LearnWeave still starts and learns normally,
`skills.status` reports `available=False`, and any operation that needs
AGSkillManager, such as promotion, raises `OptionalDependencyError` with the
install command. LearnWeave never reports a skill as promoted unless
AGSkillManager confirmed it.

To run without skills, disable the capability explicitly:

```python
from learnweave import LearnWeaveConfig
from learnweave.config import SkillsConfig

config = LearnWeaveConfig(skills=SkillsConfig(enabled=False))
```

With skill management disabled, AGSkillManager is never imported, skill
operations raise `SkillManagementDisabledError`, and learning, evidence,
governance and temporal reassessment work as usual.

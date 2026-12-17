# Install in your agent

Each skill is one directory with `SKILL.md` at its root: `learnweave` and
`learnweave-extend`. Every agent that supports the
[Agent Skills format](https://agentskills.io/specification) reads the same
directories, so there is no separate copy per agent.

## With the skills CLI

The [skills CLI](https://github.com/vercel-labs/skills) finds both skills in
the repository, detects the agents in your project and installs the skills for
each agent you choose.

```bash
npx skills add smuniharish/learnweave                             # choose interactively
npx skills add smuniharish/learnweave --skill learnweave          # the core skill
npx skills add smuniharish/learnweave --skill learnweave-extend   # the extension skill
```

Add `-g` to install for every project instead of the current one.

## Manually

Copy each complete skill directory, including `SKILL.md`, `references/`,
`scripts/` and `assets/`, into a location your agent reads. The
[`learnweave`](https://github.com/smuniharish/learnweave/tree/main/learnweave-skills/skills/learnweave)
and
[`learnweave-extend`](https://github.com/smuniharish/learnweave/tree/main/learnweave-skills/skills/learnweave-extend)
directories are in the LearnWeave repository. The `evals/` folders only test
the skills, so you can leave them out.

| Agent | Current repository | All projects |
| --- | --- | --- |
| Claude Code | `.claude/skills/<skill>/` | `~/.claude/skills/<skill>/` |
| Codex | `.agents/skills/<skill>/` | `~/.agents/skills/<skill>/` |
| Cursor | `.agents/skills/<skill>/` or `.cursor/skills/<skill>/` | `~/.agents/skills/<skill>/` or `~/.cursor/skills/<skill>/` |
| GitHub Copilot | `.agents/skills/<skill>/`, `.github/skills/<skill>/` or `.claude/skills/<skill>/` | `~/.agents/skills/<skill>/` or `~/.copilot/skills/<skill>/` |

Restart or reload the agent after copying. Other agents read the same format
from the skills directory they document.

## Verify

1. Each installed directory is named after its skill and contains `SKILL.md`.
2. From your project's Python environment, the setup check passes:

    ```bash
    python <skills directory>/learnweave/scripts/verify_setup.py
    ```

    The last line reports that every check passed.

3. If you installed `learnweave-extend`, its repository template passes the
   storage contract:

    ```bash
    cd <skills directory>/learnweave-extend
    python scripts/check_repository.py repository_template:factory --path assets
    ```

## Update

Run `npx skills update`, or replace the installed folders with the latest
directories from the repository. Each skill's `metadata.version` matches the
LearnWeave release it describes.

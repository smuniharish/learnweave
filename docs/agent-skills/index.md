# Agent Skills

LearnWeave publishes two [Agent Skills](https://agentskills.io). A skill gives
a coding agent the instructions, references, scripts and tested templates it
needs to use LearnWeave correctly. They work in Claude Code, Codex, Cursor,
GitHub Copilot and any other agent that reads the open Agent Skills format.

## Install

=== "Ask your coding agent"

    ```text title="Agent instruction"
    Install the Agent Skills from https://github.com/smuniharish/learnweave
    (learnweave-skills/skills/learnweave and
    learnweave-skills/skills/learnweave-extend) into this project, run the
    learnweave skill's scripts/verify_setup.py, then add LearnWeave to this
    application following the skill's workflow and rules.
    ```

=== "skills CLI"

    The [skills CLI](https://github.com/vercel-labs/skills) finds both skills
    in the repository and installs them for the agents in your project. It
    needs Node.js.

    ```bash
    npx skills add smuniharish/learnweave
    ```

    To install one skill, add `--skill learnweave` or
    `--skill learnweave-extend`. Add `-g` to install for every project.

=== "Manual installation"

    ```bash
    git clone --depth 1 https://github.com/smuniharish/learnweave.git
    cp -r learnweave/learnweave-skills/skills/learnweave .agents/skills/learnweave
    cp -r learnweave/learnweave-skills/skills/learnweave-extend .agents/skills/learnweave-extend
    ```

    [Install in your agent](install.md) lists the directory each agent reads.

## The skills

<div class="grid cards" markdown>

-   __[learnweave](learnweave.md)__

    ---

    Adds LearnWeave to an application: ingesting experiences, running
    learning, reviewing knowledge, retrieving it with context, recording
    whether it helped, deleting by your own IDs, and production settings.

    Includes an offline setup check and a tested end-to-end template.

-   __[learnweave-extend](learnweave-extend.md)__

    ---

    Extends LearnWeave with a pattern detector, a storage backend, an access
    policy, an event sink or a model provider.

    Includes templates with their tests and a storage contract checker.

</div>

Each skill tells the agent when to use the other one, so you can install both
and let the agent pick. If you only use LearnWeave as shipped, `learnweave`
alone is enough.

## Use them

Once a skill is installed, describe the task. The agent loads the skill whose
description matches:

| You ask | Skill |
| --- | --- |
| "Make my support bot learn from customer feedback." | `learnweave` |
| "The review queue stays empty after a learning run." | `learnweave` |
| "Retrieval returns nothing for this customer." | `learnweave` |
| "Erase everything we learned from ticket 4512." | `learnweave` |
| "Detect which queues resolve tickets reliably." | `learnweave-extend` |
| "Store LearnWeave in PostgreSQL, with tests that prove it works." | `learnweave-extend` |

You can also invoke a skill by name, for example `/learnweave` in Claude Code
and GitHub Copilot or `$learnweave` in Codex.

Both skills hold the agent to the rules that keep learning trustworthy:

- record provenance and outcomes instead of inventing them;
- let people approve knowledge, and never lower a governance threshold just to
  get knowledge through;
- pass the caller's context when retrieving, and read why knowledge was
  excluded;
- leave retrieval to RetrievalLoom instead of adding a second search path;
- never weaken a storage contract to make a test pass.

## Next steps

- [Install in your agent](install.md): where each agent looks for skills, and
  how to verify an installation.
- [Evaluation](evaluation.md): how the skills are tested and evaluated.

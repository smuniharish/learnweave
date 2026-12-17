# LearnWeave Agent Skills

This directory holds two Agent Skills that show coding agents how to use the
`learnweave` package correctly. They are not part of the Python package and
add no runtime behavior.

| Skill | Use it to |
| --- | --- |
| [`learnweave`](skills/learnweave/SKILL.md) | Add LearnWeave to an application: ingest experiences, run learning, review and approve knowledge, retrieve it with context, record usage, delete by your own IDs, configure storage and production settings, and troubleshoot |
| [`learnweave-extend`](skills/learnweave-extend/SKILL.md) | Extend LearnWeave: write a pattern detector, a storage backend, an access policy, an event sink or a model provider |

Install both with the [skills CLI](https://github.com/vercel-labs/skills),
which finds them through [`skills.sh.json`](../skills.sh.json):

```bash
npx skills add smuniharish/learnweave                          # both
npx skills add smuniharish/learnweave --skill learnweave       # one
```

Other ways to install them are in the
[documentation](https://learnweave.readthedocs.io/en/latest/agent-skills/install/).

## Layout

Each skill follows the [Agent Skills specification](https://agentskills.io/specification):

```text
skills/<skill>/
├── SKILL.md      # frontmatter, workflow, rules, gotchas, links to every file
├── references/   # focused documents, one level deep, read only when a task needs them
├── scripts/      # offline checks with --help, --json and meaningful exit codes
├── assets/       # templates the agent copies into the project, each with its tests
└── evals/        # evals.json, trigger_queries.json and the input files they use
```

| Skill | Scripts | Assets |
| --- | --- | --- |
| `learnweave` | `verify_setup.py`: checks dependency ranges and runs the whole flow offline on a temporary SQLite file | `test_learning_flow.py` |
| `learnweave-extend` | `check_repository.py`: runs the storage contract against any repository factory | `detector_template.py`, `test_detector.py`, `repository_template.py`, `test_repository_contract.py` |

Every Agent Skills host reads the same directories, so Claude Code, Codex,
Cursor and GitHub Copilot share one copy.

## Format

- `name` matches the directory. The `description` starts with "Use this skill
  when", names near misses, and hands over to the other skill where they
  meet.
- `license`, `compatibility` and `metadata.version` are set. The version
  equals the `learnweave` release the skill describes.
- `SKILL.md` stays short and links every reference with the task that needs
  it. Scripts and assets are referenced by paths relative to the skill
  directory.

## Maintaining the skills

When the public API or documented behavior changes:

1. Update the affected skill, and `metadata.version` in both skills with each
   release.
2. Check every changed snippet and claim against the code, tests or
   documentation. Leave out anything that is not implemented.
3. Add or update an eval when the change affects what an agent should do.
4. Run the checks in [`validation/README.md`](validation/README.md).

The skills are covered by the repository's Apache License 2.0; see
[LICENSE](../LICENSE).

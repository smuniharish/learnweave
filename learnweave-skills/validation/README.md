# Validating the LearnWeave skills

The `learnweave` and `learnweave-extend` skills are validated three ways:
automated checks on every change, evaluations against real tasks, and a
review of every claim against its source.

## Automated checks

Run from the repository root:

```bash
uv run pytest tests/skill
uvx --from skills-ref agentskills validate learnweave-skills/skills/learnweave
uvx --from skills-ref agentskills validate learnweave-skills/skills/learnweave-extend
```

`tests/skill` runs offline in continuous integration. For both skills it
checks that:

- the frontmatter passes `skills-ref`. `name` matches the directory, the
  description starts with "Use this skill when", `license` is `Apache-2.0`,
  and `metadata.version` equals the package version;
- `SKILL.md` has fewer than 500 lines and links every reference;
  `references/` is one level deep, and every relative link resolves;
- `SKILL.md` mentions every bundled script and asset;
- every request model named in the references is importable from a public
  module;
- `evals/evals.json` and `evals/trigger_queries.json` are well formed. The
  trigger queries are balanced, split into training and validation sets, and
  no query triggers both skills;
- `skills.sh.json` points at the skills directory.

It also runs the bundled code:

- `learnweave/scripts/verify_setup.py` passes with warnings treated as
  errors, prints valid JSON with `--json`, and requires the package's
  dependency ranges;
- `learnweave/assets/test_learning_flow.py` passes;
- the `learnweave-extend` detector and repository templates pass their tests;
- `learnweave-extend/scripts/check_repository.py` handles three cases:
    - it passes a correct repository;
    - it names the promise a broken repository violates;
    - it exits with code 2 for a factory it can't load.

## Evaluations

Each skill has an `evals/` folder, in the format described in
[Evaluating skills](https://agentskills.io/skill-creation/evaluating-skills):

- `evals.json`: realistic tasks with input files, an expected result and
  assertions a grader can verify.
- `trigger_queries.json`: 10 requests that should load the skill and 10 near
  misses that shouldn't, split 12/8 into training and validation.

To evaluate a change:

1. Copy each task's input files into fresh workspaces, one with the skill and
   one without.
2. Run each task in a new agent session. The session without the skill can
   read the installed package but not the skill, the docs or the
   repository's source.
3. Grade every assertion as passed or failed, with the evidence. Record time
   and tool calls.
4. Compare the two variants. Change the skill where the agent went wrong with
   it, or where it did no better than without it, then evaluate again.

Keep workspaces and benchmark files out of the repository.

### Latest results

No with-and-without comparison has been recorded yet. Record the first run
here: release, agent, each task, both variants, assertions passed, tool calls
and time.

## Source review

Automated checks can't tell whether guidance is correct. For every change,
check each snippet and claim against its source:

| Claim area | Source of truth |
| --- | --- |
| Public imports, request models and the package version | [`src/learnweave/`](../../src/learnweave/) package `__init__.py` files, [`pyproject.toml`](../../pyproject.toml) and the [API reference](../../docs/api/index.md) |
| Construction, components and lifecycle | [`src/learnweave/api.py`](../../src/learnweave/api.py) and [storage](../../docs/guides/storage.md) |
| Governance, review and evidence thresholds | [`src/learnweave/config.py`](../../src/learnweave/config.py), [`src/learnweave/governance/`](../../src/learnweave/governance/) and [configuration](../../docs/getting-started/configuration.md) |
| Retrieval, applicability and exclusions | [`src/learnweave/consumption/`](../../src/learnweave/consumption/) and [troubleshooting](../../docs/guides/troubleshooting.md) |
| Deletion, retention and deletion events | [`src/learnweave/experiences/`](../../src/learnweave/experiences/), [`src/learnweave/temporal/`](../../src/learnweave/temporal/) and [storage](../../docs/guides/storage.md) |
| Access control and events | [`src/learnweave/core/`](../../src/learnweave/core/) and [access and events](../../docs/guides/access-and-events.md) |
| Detectors | [`src/learnweave/intelligence/`](../../src/learnweave/intelligence/) |
| Repositories and their contract | [`src/learnweave/repositories/`](../../src/learnweave/repositories/) |
| Model providers | [`src/learnweave/integrations/`](../../src/learnweave/integrations/) and [model endpoint](../../docs/guides/model-endpoint.md) |
| Working patterns | [`examples/`](../../examples/) and [`tests/`](../../tests/) |

If a behavior has no implementation, test or documentation, leave it out of
the skill rather than infer it.

## Routing matrix

Check that the descriptions send each task to the right skill:

| Task | Skill | Route | Avoids |
| --- | --- | --- | --- |
| "Make my agent learn from its past runs." | `learnweave` | Ingest with provenance and outcomes, run learning, review, retrieve with context. | Activating knowledge without review. |
| "The review queue is always empty." | `learnweave` | `knowledge.list`, `status_reason`, sources and outcomes. | Lowering the fallback governance policy. |
| "Retrieval returns nothing." | `learnweave` | Read `excluded` and `warnings`; pass the missing context. | Adding a second search path. |
| "Erase a customer's feedback." | `learnweave` | `DeleteExperiencesRequest(external_refs=...)` with a reason code. | Rebuilding LearnWeave identifiers. |
| "Find which queues resolve tickets reliably." | `learnweave-extend` | The detector template and its tests through a learning run. | Claims of causation; changing internals. |
| "Store LearnWeave in PostgreSQL." | `learnweave-extend` | The repository template, `check_repository.py` and a `DURABLE` declaration. | Skipping or weakening a contract promise. |
| "Only real people may approve knowledge." | `learnweave-extend` | An `AccessPolicy` with `identify`. | Trusting a reviewer name in the request. |
| "Add vector search to LearnWeave." | Neither | Retrieval belongs to RetrievalLoom. | Building a second retrieval engine. |

# Evaluation

The skills are checked automatically on every change and evaluated against
realistic tasks.

## Automated checks

The repository's test suite validates both skills in continuous integration:

- the frontmatter follows the Agent Skills specification, and each skill's
  version matches the package version;
- every reference is linked from `SKILL.md`, and every link resolves;
- every `learnweave` import in a skill names a public export, and every
  request model it mentions exists;
- the setup check passes with warnings treated as errors and requires the
  same dependency ranges as the package;
- the bundled templates pass their own tests;
- the storage contract checker passes the repository template, names the
  promise a broken repository violates, and refuses a factory it can't load;
- the evaluation files are well formed, and no request should trigger both
  skills.

## Task evaluations

Each skill has an `evals/` folder in the
[Agent Skills evaluation format](https://agentskills.io/skill-creation/evaluating-skills):

- `evals.json` has realistic tasks, each with input files, an expected result
  and assertions a grader can check.
- `trigger_queries.json` has 10 requests that should load the skill and 10
  near misses that shouldn't, split into training and validation sets.

To evaluate a change, run each task in a fresh agent session with the skill
and again without it, grade every assertion with evidence, and compare.
Change the skill where the agent went wrong with it, or where it did no better
than without it.

No with-and-without comparison has been published yet.

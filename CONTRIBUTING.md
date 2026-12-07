# Contributing to LearnWeave

Thank you for helping improve LearnWeave.

## Before you start

Open an issue to discuss a substantial change before writing code, especially
anything that touches a public request model, the storage schema, or the
boundaries with RetrievalLoom and AGSkillManager. Small fixes and documentation
improvements can go straight to a pull request.

## Development setup

```bash
git clone https://github.com/smuniharish/learnweave.git
cd learnweave
uv sync --all-extras --group dev --group docs
```

## What a pull request needs

- Focused changes with a clear description of the problem and the fix.
- Tests for new or changed behaviour. Line and branch coverage stay at 100%.
- Passing checks:

  ```bash
  uv run ruff check .
  uv run ruff format --check .
  uv run pyrefly check
  uv run pytest -m "not live_llm" --cov=learnweave --cov-branch
  uv run zensical build --strict
  ```

- Updated documentation and a `CHANGELOG.md` entry for user-visible changes.
- Re-rendered diagrams when a Mermaid source changes
  (`node scripts/render-diagrams.mjs`).

## Design rules

- One validated request object per public operation.
- RetrievalLoom is the only retrieval engine; AGSkillManager owns the skill
  lifecycle. Do not reimplement either.
- Model output is untrusted. It never creates evidence, verifies observations,
  activates knowledge or publishes a skill.
- Scope, provenance and the audit trail are mandatory. History is superseded,
  never overwritten.

## Security issues

Do not open public issues for vulnerabilities. See [SECURITY.md](SECURITY.md).

## License

By contributing, you agree that your contributions are licensed under the
Apache License 2.0.

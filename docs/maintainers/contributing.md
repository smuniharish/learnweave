# Contributing

Set up a development environment and make your first change. Contributions are
welcome. The full guide, including how to propose changes and what a pull
request needs, is
[CONTRIBUTING.md](https://github.com/smuniharish/learnweave/blob/main/CONTRIBUTING.md)
in the repository.

## Set up

```bash
git clone https://github.com/smuniharish/learnweave.git
cd learnweave
uv sync --all-extras --group dev --group docs
```

## Check a change

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyrefly check
uv run pytest -m "not live_llm" --cov=learnweave --cov-branch --cov-report=term-missing
uv run zensical build --strict
uv run python scripts/check_site_links.py
node scripts/render-diagrams.mjs --check
```

All of these run in continuous integration on every pull request. See
[Testing](testing.md) for the test layout and the live suite.

## Edit a diagram

The diagrams in this documentation are Mermaid sources under `diagrams/`,
rendered to PNG under `docs/assets/diagrams/` with the shared theme in
`diagrams/mermaid-config.json`. After you edit a source, render it with
Mermaid CLI 12.2.0 (Node.js 22.13 or later):

```bash
npm install --global --allow-scripts=puppeteer @mermaid-js/mermaid-cli@12.2.0
node scripts/render-diagrams.mjs
```

Only diagrams whose source, theme, renderer version or image changed are
re-rendered, because different browser builds produce slightly different PNG
bytes for the same diagram. Pass `--force` to re-render every diagram.

To render with a browser you already have instead of the one Puppeteer
downloads, set `PUPPETEER_EXECUTABLE_PATH` to its executable. Commit the
source, the image and the updated `docs/assets/diagrams/manifest.json`
together. The manifest records the renderer version, render options and the
SHA-256 checksums of the theme, every source and every image, so
`node scripts/render-diagrams.mjs --check` fails when a source or image changed
without re-rendering, an image is missing, is not a PNG or has no source, or
when a page references a diagram that does not exist or a diagram is not used
by any page.

## Guidelines

- Every public operation takes one validated request object and is async.
- Keep the boundaries: RetrievalLoom is the only retrieval engine and
  AGSkillManager owns the skill lifecycle. Do not add a second index, ranker
  or skill store. See [Boundaries](../architecture/boundaries.md).
- Model output never creates evidence, verifies observations, activates
  knowledge or publishes a skill. Validate every model response locally.
- Never weaken scope enforcement, provenance or the audit trail. History is
  superseded, not overwritten.
- Import AGSkillManager lazily, and only when skill management is enabled.
- Keep line and branch coverage at 100%.
- Update the documentation and the changelog with every user-visible change.

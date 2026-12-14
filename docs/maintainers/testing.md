# Testing

The suite is deterministic and offline by default: tests use an injected
clock, an in-memory or temporary SQLite repository, a fake RetrievalLoom
gateway where ranking is not under test, and a scripted model provider.

## Layout

| Files | Cover |
| --- | --- |
| `test_core.py`, `test_repositories.py` | Identifiers, scope, redaction, and the in-memory and SQLite repositories, including migrations and retention. |
| `test_experiences.py` ... `test_evaluation.py` | One file per domain: experiences, patterns, detectors, learning, evidence, knowledge, governance, temporal, consumption and evaluation. |
| `test_deletion.py`, `test_deletion_events.py` | Deletion and pattern reassessment over the complete surviving history, including histories larger than the run limits, paging failures, pending reassessment and retries; the deletion event outbox. |
| `test_claims.py`, `test_provenance.py`, `test_security.py` | Fact preservation in reworded model claims; the provenance classification of human authorship; access control, isolation and production defaults. |
| `test_exports.py` | Every exported name resolves, is unique and is documented, and every documented import path resolves. |
| `test_orchestration.py`, `test_end_to_end.py`, `test_api.py` | Learning runs, retries and partial failures; whole-flow scenarios; the facade lifecycle. |
| `test_retrievalloom.py` | The RetrievalLoom adapter against a real in-process RetrievalLoom engine. |
| `test_skills.py`, `test_agskillmanager.py` | The skill capability; the AGSkillManager adapter against a real `SkillManager`. |
| `test_llm.py`, `test_assistant.py` | The model adapter over a mocked transport, and model-assisted tasks. |
| `test_examples.py` | Runs every script in `examples/` (marker `examples`). |
| `test_live_llm.py` | One structured call to a real endpoint (marker `live_llm`). |

## Run the suite

```bash
uv run pytest -m "not live_llm" --cov=learnweave --cov-branch --cov-report=term-missing
```

Coverage must stay at 100% for lines and branches. Skip the slower example
runs while iterating with `-m "not live_llm and not examples"`.

## Without the skills extra

LearnWeave must work when AGSkillManager is not installed. Continuous
integration runs the suite in an environment without the extra; the
AGSkillManager contract tests and the skill-promotion example are skipped
there, and everything else must pass:

```bash
uv sync --group dev   # without --all-extras, so AGSkillManager is removed
uv run pytest -m "not live_llm" -p no:cov
```

Run `uv sync --all-extras --group dev --group docs` afterwards to restore the
full environment.

## Local model examples

`dense_retrieval` and `local_model_pipeline` read models from `models/` and
are skipped when a model is missing. `local_model_pipeline` also needs the
`examples` dependency group (`torch`, `transformers`), which is not part of
the default environment:

```bash
uv sync --all-extras --group dev --group examples
uv run pytest tests/test_examples.py -p no:cov
```

## Live model test

The live test is skipped unless a model endpoint is configured through the
environment:

| Variable | Meaning |
| --- | --- |
| `LEARNWEAVE_LLM_BASE_URL` | Base URL of a chat-completions endpoint. |
| `LEARNWEAVE_LLM_MODEL` | Model identifier. |
| `LEARNWEAVE_LLM_API_KEY` | Optional bearer token. |

```bash
uv run pytest -m live_llm --no-cov
```

Never commit these values or an `.env` file. In CI the live job runs only on
manual dispatch, with the values stored as repository secrets.

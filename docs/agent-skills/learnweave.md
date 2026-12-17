# learnweave

The `learnweave` skill teaches a coding agent to add LearnWeave to a Python
application or agent and to diagnose it when learning doesn't produce what
you expect.

## When the agent uses it

- Recording executions, feedback, observations and outcomes as experiences.
- Running learning, and reviewing and approving the knowledge it proposes.
- Retrieving applicable knowledge with the caller's context, and recording
  whether it helped.
- Deleting experiences by the IDs your system already uses.
- Configuring durable storage, access control and governance for production.
- Troubleshooting: knowledge that never reaches review, retrieval that returns
  nothing, failed deletions or learning runs.

For a custom detector, storage backend, access policy, event sink or model
provider, the agent switches to [learnweave-extend](learnweave-extend.md).

## What it contains

| Part | Purpose |
| --- | --- |
| `SKILL.md` | The workflow checklist, the rules and the common mistakes |
| `references/` | API summary, governance, retrieval, storage and deletion, production, troubleshooting |
| `scripts/verify_setup.py` | Checks Python and dependency versions, then runs the whole flow offline on a temporary SQLite file |
| `assets/test_learning_flow.py` | A tested template for the agent's own end-to-end test |

## The workflow it follows

The agent runs the setup check first and opens one LearnWeave instance per process, ingests every experience
with provenance and an `external_id`, and runs learning on a schedule rather
than per request. It surfaces proposed knowledge for a person to approve,
retrieves with the caller's context, and reads `excluded` and `warnings`
before concluding nothing applies.

## Check an installation

From your project's Python environment:

```bash
python <skills directory>/learnweave/scripts/verify_setup.py
```

Add `--json` for one JSON object. The script never contacts a model endpoint;
it reports whether one is configured.

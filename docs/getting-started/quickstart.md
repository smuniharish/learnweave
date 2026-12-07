# Quickstart

This walkthrough records twelve attempts by agents to recover from HTTP 503
errors, learns a recovery procedure from them, approves it, and retrieves it.
It runs without the `skills` extra.

<!-- fmt: off -->
```python title="examples/quickstart.py"
--8<-- "examples/quickstart.py"
```
<!-- fmt: on -->

Run it from a checkout:

```bash
uv run python examples/quickstart.py
```

## What happened

1. **Ingest.** Each `ExperienceInput` carries a type, context, provenance and an
   outcome. LearnWeave stores it as an immutable `Experience` in the mandatory
   `Scope`. The `external_id` makes repeated ingestion idempotent.
2. **Learn.** `learning.run` discovers patterns, such as "these steps in this
   context usually succeed". It synthesizes a knowledge candidate, records
   statistical evidence, and assesses it against the governance policy.
3. **Review.** The default policy requires a person. The candidate waits in the
   review queue as `pending_review` until a reviewer approves it.
   `expected_version` guards against approving a version that changed under you.
4. **Retrieve.** RetrievalLoom ranks the knowledge. LearnWeave then re-checks
   every hit against its own records: status, scope, applicability to the
   supplied context, temporal validity and freshness.

Next, read [Concepts](../concepts/index.md) or browse the
[examples](../examples/index.md), which include skill promotion with
AGSkillManager.

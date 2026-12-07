# Examples

The repository's `examples/` directory holds a quickstart and ten complete scenarios. Each
script runs offline from a fixed clock with no network access and no
credentials, prints what happens at every step, and is executed by the test
suite so it stays correct.

```console
uv run python examples/quickstart.py
uv run --extra skills python examples/http_503_recovery.py
```

Only `http_503_recovery.py` needs the `skills` extra. The other scripts disable
skill management, or only check skill eligibility, which needs no
AGSkillManager.

## Scenarios

| Script | Domain | What it shows |
| --- | --- | --- |
| `quickstart.py` | Operations | Experiences become governed, retrievable knowledge. |
| `http_503_recovery.py` | AI agents | A recovery procedure learned from agent runs is proposed, approved and promoted to a skill through AGSkillManager. Revoking the knowledge then removes the skill. |
| `database_recovery.py` | Data platform | A runbook validated by drills depends on PostgreSQL 15. A change-based reassessment for PostgreSQL 16 sends it back to review, and every version is kept. |
| `deployment_procedure.py` | Delivery | Durable SQLite storage, idempotent learning runs, and knowledge re-indexed from the authoritative store after a restart. |
| `user_preference.py` | Customer experience | Repeated feedback becomes preference knowledge scoped to one customer. Skill eligibility explains why it is not a skill. |
| `tool_reliability.py` | AI agents | A recurring tool failure becomes a reliability warning that agents can retrieve. It is knowledge, not a skill. |
| `sensor_anomaly.py` | Manufacturing | One critical reading is meaningful from a single occurrence, but still needs corroboration and human review. |
| `supplier_performance.py` | Supply chain | A performance pattern is later contradicted by an audit. The contradiction is kept, lowers evidence strength, and is shown to consumers. |
| `customer_support.py` | Support | Model-assisted interpretation of free text, validated against a schema and never ingested or activated on its own. Uses a scripted model, not a network call. |
| `process_bottleneck.py` | Business process | Knowledge becomes due for review, then stale. It stays usable with warnings, consumers can require freshness, and new evidence renews it. |
| `safety_incident.py` | Safety | A critical contradicting incident report suspends active knowledge immediately, and it cannot be reactivated while the contradiction stands. |

## How the scenarios map to the domains

![Example coverage](../assets/diagrams/examples-map.png){ .diagram }

## Writing your own

- Use a fixed clock through `Components(clock=...)` when you want
  reproducible output. Production code should use the default clock.
- Give every experience a stable `external_id` so re-ingesting the same
  batch is idempotent.
- Pass `principal` on requests when you configure an access policy.
- Read `LearningRun.stages` after a run. A stage can fail while others
  complete; see [Troubleshooting](../guides/troubleshooting.md).

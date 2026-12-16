# Examples

The repository's `examples/` directory holds a quickstart and nineteen
complete scenarios. All of them run on the same LearnWeave core; the domains
differ only in their data and configuration. Each script prints what happens at
every step and is executed by the test suite so it stays correct.

By default every example runs offline from a fixed clock, with no network
access and no credentials, and produces the same output on every run. No
example requires a live endpoint.

!!! note "Illustrative only"
    The examples use synthetic data. They demonstrate LearnWeave's behaviour
    and are not operational, medical, financial or safety guidance.

```console
uv run python examples/quickstart.py
uv run python examples/http_503_recovery.py
```

## Examples that can use a live model

Only `customer_support.py` can make network requests. When
`LEARNWEAVE_LLM_BASE_URL` and `LEARNWEAVE_LLM_MODEL` (and, if the endpoint
needs one, `LEARNWEAVE_LLM_API_KEY`) are set, it sends every model step to that
chat-completions endpoint. Without them it uses a scripted model, so the run
stays offline and deterministic. The test suite always runs the examples with
these variables removed.

## Examples that need local models

These examples read model files from disk and never download them. They make
no network requests.
`dense_retrieval.py` also needs a local copy of the
[BAAI/bge-m3](https://huggingface.co/BAAI/bge-m3) ONNX export in `models/bge-m3`,
or in the directory named by `LEARNWEAVE_BGE_M3_DIR`. Nothing is downloaded,
and the test suite skips the example when the model is absent.

`local_model_pipeline.py` adds two more local models,
[BAAI/bge-reranker-v2-m3](https://huggingface.co/BAAI/bge-reranker-v2-m3) in
`models/bge-reranker-v2-m3` and UltraBERT-150M-nli in `models/UltraBERT-150M-nli`
(or `LEARNWEAVE_RERANKER_DIR` and `LEARNWEAVE_NLI_DIR`). They run on PyTorch, so
this example also needs the `examples` dependency group, which installs `torch`
and `transformers`:

```console
uv sync --all-extras --group dev --group examples
uv run python examples/local_model_pipeline.py
```

The group is not part of the default environment or of continuous
integration; the test suite skips the example when the group or a model is
missing.

## Scenarios

| Script | Domain | What it shows |
| --- | --- | --- |
| `quickstart.py` | Operations | Experiences become governed, retrievable knowledge. |
| `http_503_recovery.py` | AI agents | A recovery procedure learned from agent runs is approved, strengthened by a chaos test and retrieved. Revoking it removes it from retrieval. |
| `database_recovery.py` | Data platform | A runbook validated by drills depends on PostgreSQL 15. A change-based reassessment for PostgreSQL 16 sends it back to review, and every version is kept. |
| `deployment_procedure.py` | Delivery | Durable SQLite storage, idempotent learning runs, and knowledge re-indexed from the authoritative store after a restart. |
| `user_preference.py` | Customer experience | Repeated feedback becomes preference knowledge scoped to one customer, and is excluded for everyone else. |
| `tool_reliability.py` | AI agents | A recurring tool failure becomes a reliability warning that agents can retrieve before choosing a tool. |
| `sensor_anomaly.py` | Manufacturing | One critical reading is meaningful from a single occurrence, but still needs corroboration and human review. |
| `supplier_performance.py` | Supply chain | A performance pattern is later contradicted by an audit. The contradiction is kept, lowers evidence strength, and is shown to consumers. |
| `customer_support.py` | Support | Model-assisted interpretation of free text, validated against a schema and never ingested or activated on its own. With `LEARNWEAVE_LLM_*` set, every model step, including tickets that tell the model to verify and approve, uses that live endpoint; without it, a scripted model keeps the run offline. |
| `process_bottleneck.py` | Business operations | Knowledge becomes due for review, then stale. It stays usable with warnings, consumers can require freshness, and new evidence renews it. |
| `safety_incident.py` | Safety | A critical contradicting incident report suspends active knowledge immediately, and it cannot be reactivated while the contradiction stands. |
| `defect_resolution.py` | Software engineering | A flaky-test fix is learned from CI defect resolutions. A mis-recorded outcome is corrected without altering the original, and retries are learned as a failing remedy. |
| `fraud_investigation.py` | Finance and risk | Confirmed fraud on synthetic transactions becomes a high-risk control. Corroborating evidence and a human review are required, and consumers see the conditions it applies under. |
| `clinical_handoff.py` | Healthcare | A handoff checklist learned from synthetic ward records, with no patient data, needs review and stays within one hospital's scope. |
| `delivery_disruption.py` | Logistics | A route-rebalancing playbook becomes due for review. Its aged evidence blocks re-approval until a new audit is recorded. |
| `incident_response.py` | Cybersecurity | A phishing playbook supported by analyst feedback is contradicted by a red-team finding, shown to consumers with a warning, and suspended. |
| `learning_intervention.py` | Education | A tutoring approach learned from synthetic cohorts is measured in use against a baseline through usage records and effectiveness. |
| `dense_retrieval.py` | Operations | A question that shares no words with the learned procedures finds nothing on the default lexical engine. With a RetrievalLoom engine that has a local bge-m3 embedding model, the matching procedure ranks first. |
| `local_model_pipeline.py` | Operations | The same question through RetrievalLoom with bge-m3 dense retrieval, a bge-reranker-v2-m3 cross-encoder and UltraBERT NLI. Both later stages fail rather than degrade, and the example prints each model's scores and judgements. |
| `design_validation.py` | Physical engineering | Fatigue tests and failure analysis show a larger fillet radius prevents cracking. Test-rig experiments lift the evidence so it can be approved. |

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

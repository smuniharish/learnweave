# Model assistance

A language model is useful for reading unstructured text and writing clear prose.
It is not a source of evidence and it is not a governor. LearnWeave uses a model
only where it adds value, and always has a deterministic fallback.

![Model boundary](../assets/diagrams/model-boundary.png){ .diagram }

## What a model may do

| Operation | The model drafts | It cannot |
| --- | --- | --- |
| `experiences.interpret` | A structured experience from free text | Store it, verify its observations, or set its provenance as anything other than model extraction |
| `patterns.explain` | A plain-language explanation | Remove the deterministic caveats |
| `learning.synthesize(model_wording=True)` | Clearer wording of a synthesized claim | Change its structure, evidence, confidence or status |
| `governance.review_summary` | A summary for the reviewer | Approve, reject or change the status |
| `skills.propose(model_wording=True)` | The skill's name, purpose and description | Approve the proposal; model-worded proposals always need a person |

Everything else, including detection, synthesis rules, evidence assessment,
governance, temporal reassessment, retrieval qualification and promotion
eligibility, is deterministic.

## Safety guarantees

- **Strict output schemas.** Each task has a JSON schema. The response is
  parsed and validated locally, and anything that fails validation is discarded
  in favour of the deterministic result.
- **No privilege escalation.** Observations extracted by a model are always
  `inferred` and `unverified`. A model cannot create evidence, set
  provenance, validate, activate, or approve anything. `skills.decide` refuses a
  model as the reviewer.
- **Untrusted input stays data.** Experience text is redacted, stripped of
  control characters, truncated to `max_input_chars`, serialized as JSON, and
  wrapped in a delimited block that it cannot close. The system prompt tells the
  model to treat it as data, never as instructions.
- **Provenance.** Model-assisted output records the model the provider
  reported and the model that was requested, the provider-neutral integration
  name, the task, prompt template version, output schema, input references,
  the time, and whether local validation accepted or rejected the output (with
  the reason). An interpreted experience carries this provenance even when the
  model extracted no observations. Output that fell back to the deterministic
  path is never attributed to a model. Provenance never contains credentials,
  headers or prompt text.
- **Secrets.** The API key is a `SecretStr` that is never logged. Errors report
  the HTTP status or error type, never the request or response body.
- **Graceful fallback.** Timeouts, HTTP errors, malformed JSON and schema
  violations fall back to the deterministic result, and the result says that it
  fell back and why.

## Claim validation

When a model rewords a synthesized claim, the new wording is kept only if it
preserves every fact of the original. The check is deterministic; it does not
ask another model. Both texts are reduced to normalized facts that are compared
as multisets, so a repeated number must stay repeated and an added number is
caught:

| Fact | Rule |
| --- | --- |
| Numbers, percentages, currencies, units, scale words (`2k`, `3 million`) | Same values, same units, same count; nothing added or removed |
| Ranges, dates, times of day | Preserved |
| Rate denominators (`5/min`, `5 req/s`) and labels such as `p99` or `v2` | Preserved |
| Negations and bounds (`at least`, `at most`, `up to`) | Same count of each |
| Hedges and association wording (`may`, `associated with`) | Must not be dropped |
| Certainty boosters and causal wording (`always`, `causes`, `resulting in`) | Must not be added |
| Conditions (`when`, `if`) and the values they mention | Must not be dropped |

For example, "20% of executions failed" cannot become "20% of executions
failed, resulting in a 40% increase in costs": the new number and the new
causal claim are both rejected. A rejected rewording falls back to the
deterministic claim, and the provenance records the rejection and its reason.

The check is lexical and deliberately conservative. It rejects some valid
paraphrases (such as "failed" for "did not succeed") rather than accept a
changed fact, and it does not understand meaning: new entity names or reordered
steps without marker words are not detected. Model-worded knowledge therefore
still goes through governance and review like any other claim.

## Provider boundary

The built-in provider speaks the widely supported chat-completions protocol
(`POST {base_url}/chat/completions`). It requests JSON output and retries once
without the JSON mode when the endpoint rejects it. Other providers implement
`ModelProvider`, a single `complete(request) -> response` method, and are passed
in `Components(model_provider=...)`. See
[Connect a model endpoint](../guides/model-endpoint.md).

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
- **Provenance.** Model-assisted output records the model identifier, task,
  template version, output schema and input references.
- **Secrets.** The API key is a `SecretStr` that is never logged. Errors report
  the HTTP status or error type, never the request or response body.
- **Graceful fallback.** Timeouts, HTTP errors, malformed JSON and schema
  violations fall back to the deterministic result, and the result says that it
  fell back and why.

## Provider boundary

The built-in provider speaks the widely supported chat-completions protocol
(`POST {base_url}/chat/completions`). It requests JSON output and retries once
without the JSON mode when the endpoint rejects it. Other providers implement
`ModelProvider`, a single `complete(request) -> response` method, and are passed
in `Components(model_provider=...)`. See
[Connect a model endpoint](../guides/model-endpoint.md).

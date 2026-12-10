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
  provenance, validate, activate, or approve anything. Reviews and skill decisions are
  accepted only from a principal the access policy identifies as a human, and
  model-derived provenance can never be presented as human-authored.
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
preserves every fact of the original. This check is deterministic and asks no
other model (an optional [meaning check](#checking-meaning-with-an-nli-model)
can be added). Both texts are reduced to normalized facts, and quantities
are compared as multisets, so a repeated number must stay repeated and an added
number is caught:

| Fact | Rule |
| --- | --- |
| Quantities: integers, decimals, signs, scientific notation, scale words (`2k`, `3 million`) and number words (`one hundred and twenty-five`) | Same values, same written precision (`5.0` is not `5`), same count |
| Units and their prefixes | Kept with the value: `5 ppm` is not `5 ppb`, `10 ms` is not `10 s`, `5 kg` is not `5 g`, `100 MHz` is not `100 GHz`, `%` is not percentage points. Unit names equal their symbols (`10 milliseconds` is `10 ms`); unknown units are kept verbatim |
| Ranges, ratios, rates, currencies, dates and times of day | Boundaries, denominators and currencies preserved |
| Identifiers and names (`error_code`, `p99`, `v1.2.3`, `HTTP/2`, product and system names) | Preserved; no substitution |
| Negation, bounds (`at least`, `up to`), hedges (`may`) and alternatives (`or`) | Same count of each |
| Certainty and causal wording (`always`, `causes`, `resulting in`) | Must not be added |
| Conditions, exclusivity and the values conditions mention (`when`, `if`, `only`) | Must not be dropped or weakened |
| Comparisons, order, direction, polarity and outcome | Same sides, same direction (`A faster than B` cannot become `B faster than A`) |
| Vocabulary | Every content word of the rewording comes from the original, and none is dropped |
| Hidden and control characters | Never accepted |

Formatting that provably keeps the value is accepted, for example thousands
separators (`1,000` and `1000`), a unit name instead of its symbol, a
spelled-out number, or the converse of a comparison (`A faster than B` as
`B slower than A`).

For example, "20% of executions failed" cannot become "20% of executions
failed, resulting in a 40% increase in costs": the new number and the new
causal claim are both rejected. A rejected rewording falls back to the
deterministic claim, and the provenance records the rejection and its reason,
with credential-like text redacted. Log messages name only the kinds of
problem found, never the claim or the model's wording.

The check is lexical and deliberately conservative. It rejects many valid
paraphrases (such as "failed" for "did not succeed") rather than accept a
changed fact, and on its own it cannot establish that two sentences mean the
same thing.

### Checking meaning with an NLI model

To also check meaning, pass a RetrievalLoom NLI component (any `NLIABC`
implementation, such as a local cross-encoder) as
`Components(claim_entailment=...)`. After the lexical check passes, the
rewording is judged in both directions: the original must entail the
rewording (nothing added) and the rewording must entail the original (nothing
dropped), each with at least `ModelConfig.min_claim_entailment` confidence
(default 0.9). A neutral or contradicting judgement, low confidence, an invalid
answer or a failed call all keep the deterministic claim. Accepted wording
records the NLI model in `ModelProvenance.verified_by`.

```python
lw = LearnWeave(
    LearnWeaveConfig(model=model_config),
    components=Components(claim_entailment=my_nli),  # you own and initialize it
)
```

An NLI model is itself a model: it lowers the chance that a changed meaning is
accepted, but it does not prove equivalence. Model-worded knowledge therefore
still goes through governance and review like any other claim, and the wording
never changes its evidence.

## Provider boundary

The built-in provider speaks the widely supported chat-completions protocol
(`POST {base_url}/chat/completions`). It requests JSON output and retries once
without the JSON mode when the endpoint rejects it. Other providers implement
`ModelProvider`, a single `complete(request) -> response` method, and are passed
in `Components(model_provider=...)`. See
[Connect a model endpoint](../guides/model-endpoint.md).

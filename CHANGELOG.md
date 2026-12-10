# Changelog

All notable changes to LearnWeave are documented in this file. The format is
based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Initial `0.1.0` development release of the `LearnWeave` facade, with an
  async context manager and one validated request object per public operation.
- Experience management: immutable experiences, observations and one canonical
  outcome per experience, with mandatory scope and provenance, idempotent
  ingestion and correction by supersession.
- Experience intelligence: deterministic detectors for frequency, trend,
  sequence, correlation, behavioural, success, failure, recovery, performance,
  anomaly, temporal, constraint, preference and composite patterns, with
  stable pattern identity and immutable versions.
- Learning and knowledge synthesis: knowledge candidates and versioned
  knowledge artifacts, with deterministic synthesis and optional
  model-assisted drafting.
- Evidence and assessment: evidence records with source independence,
  duplicate-source detection, retained contradictions and separate strength,
  confidence, validation, freshness, applicability and effectiveness signals.
- Temporal intelligence: bitemporal validity, review intervals, expiry, decay,
  and time, evidence, change, drift, usage, policy, external-event and human
  reassessment triggers.
- Knowledge governance: policy-driven assessment, human review, activation,
  suspension, retirement, revocation, supersession and an audit trail.
- Knowledge consumption through RetrievalLoom, with every result re-checked
  against authoritative state, and stale-index detection and reconciliation.
- Learning evaluation of operational effectiveness.
- Learning orchestration with idempotency, bounded retries, timeouts,
  cancellation, concurrency limits and independently recoverable steps.
- Skill management through AGSkillManager (`skills` extra): promotion
  eligibility, promotion proposals, idempotent promotion, approval policy and
  lifecycle synchronization. Enabled by default, with automatic promotion off.
- A provider-neutral model boundary with a chat-completions adapter, strict
  schema validation, prompt-injection fencing and deterministic fallback.
- In-memory and SQLite repositories with schema migrations, retention and
  derived-knowledge impact analysis.
- Documentation, illustrative example scenarios and a container image for
  offline validation.
- `Deployment.PRODUCTION`: refuses to start with `AllowAllPolicy` or in-memory
  storage. `Deployment` is exported from `learnweave`.
- `ScopedAccessPolicy` with `AccessGrant`, a deny-by-default policy for
  multi-tenant use, and `DenyAllPolicy`.
- Deterministic claim validation for model-worded claims: numbers (with
  multiplicity), units, currencies, percentages, ranges, rates, labels such as
  `p99`, dates, negation, bounds, hedges, certainty, causal wording and
  conditions must be preserved.
- `ModelProvenance` records the requested model, integration, generation time
  and validation result (`ModelValidation`), and interpreted experiences keep it
  even when no observation was extracted.
- `DeletionImpact` reports `already_deleted`, `revised_patterns` and
  `retired_patterns`; deleted experiences leave content-free
  `DeletedExperience` tombstones.
- `RetryPolicy.jitter` (default 0.2) randomizes retry delays.
- AGSkillManager version check: only the supported major version (3.x) is
  accepted.
- Examples for software engineering, finance and risk, healthcare (synthetic
  data), logistics, cybersecurity, education and physical engineering, so that
  every documented domain has an executable, tested scenario.
- `examples/dense_retrieval.py`: dense retrieval through a user-supplied
  RetrievalLoom engine with a local bge-m3 ONNX embedding model. LearnWeave
  itself still performs no retrieval.
- `examples/local_model_pipeline.py`: dense retrieval, cross-encoder reranking
  (bge-reranker-v2-m3) and NLI (UltraBERT-150M-nli) through RetrievalLoom
  component contracts, with every model read from local disk.
- `examples` dependency group (`torch`, `transformers`) for the PyTorch-based
  example models. It is not installed by default or in continuous integration.
- `LifecycleState` (exported from `learnweave`) and `LearnWeave.state` report
  whether an instance is not started, starting, started, closing, waiting for a
  cleanup retry, or closed.
- `Durability` and `Repository.durability`: repositories declare whether they
  keep records across restarts. `SQLiteRepository` is `DURABLE`,
  `InMemoryRepository` is `EPHEMERAL`, and the default is `UNKNOWN`.
- `DeletionReason` reason codes, `deletion_actor` and `SYSTEM_ACTOR` for
  content-free deletion records.
- Claim validation now covers scientific notation, number words (including
  compound forms such as "one hundred and twenty-five"), unit prefixes and
  names, percentage points, basis points, `ppm`/`ppb`, unknown units, written
  precision, identifiers, version strings, names, comparisons, order,
  direction, polarity, outcome, exclusivity, alternatives and vocabulary, and
  rejects hidden or control characters.
- Tests that every exported name resolves, is unique and is documented.
- `Components(claim_entailment=...)`: an optional RetrievalLoom NLI component.
  A model-reworded claim is then used only when it and the detected claim
  entail each other with at least `ModelConfig.min_claim_entailment`
  confidence (default 0.9); otherwise, or when the check fails, the detected
  claim is kept. `ModelProvenance.verified_by` records the NLI model.
- SQLite deletes with `secure_delete` and truncates the write-ahead log after a
  deletion, so erased content does not linger in free pages or log frames. If a
  reader holds the log open, truncation is retried on later writes and on
  close.
- A content-free `experience.deleted` event for each newly deleted experience,
  carrying only the reason code.
- `node scripts/render-diagrams.mjs` re-renders only diagrams whose source,
  theme, renderer version or image changed; `--force` re-renders all of them.

- `Provenance.origin` (`ProvenanceOrigin`): one rule classifies every record
  as human-authored, system-observed, agent-generated, model-generated,
  model-extracted, derived or hybrid, whatever its declared source kind.
- `AccessPolicy.identify` and `Identity`: human decisions are recorded under
  the identity the access policy establishes, never a name from the request.
- A durable deletion-event outbox: `DeletionEvent`, `DeliveryState`,
  `experiences.deletion_events` and `experiences.deliver_deletion_events`
  (`DeletionEventsRequest`, `DeliverDeletionEventsRequest`, `DeliveryReport`).
- `ReconciliationStatus` reports whether a RetrievalLoom reconciliation was
  complete, partial or failed.
- `TrendStatistic` and `TrendDirection`: trend patterns report slope, standard
  error, confidence interval and fit instead of a success rate.
- `EffectDirection`, `ExcludedEvidence` and `ExclusionReason`.
- `Repository.find_any` and `Repository.page`, used to load experiences in
  bounded pages.

### Changed

- The last `GovernanceConfig` policy must select every artifact (no
  `knowledge_types`, no `namespaces`, `min_risk` `low`), so an artifact is never
  governed by a policy written for other knowledge.
- Authorization fails closed: a policy that raises or returns anything other
  than `True` denies the operation.
- `DeleteExperiencesRequest.reason` is a `DeletionReason` code rather than free
  text, and deletion records store an e-mail actor as a pseudonym. Free-text
  justifications tended to repeat the content being erased.
- `Deployment.PRODUCTION` requires a repository whose `durability` is
  `Durability.DURABLE`; custom repositories must declare it.
- Learning-run stages are authorized with the principal that started the run,
  including automatic skill promotion.
- SQLite requires write-ahead logging with `synchronous=FULL`, creates new
  database directories and files readable only by their owner on POSIX
  systems, and reports driver failures as `StorageError`. Both repositories
  raise `ClosedError` after `close()` instead of reopening.
- `LearnWeave.start()` and `close()` track each owned resource. Concurrent
  starts initialize once; a failed or cancelled start releases what it opened
  and can be retried; `close()` waits for an in-progress start, attempts every
  release even when one fails, is never interrupted midway by cancellation, and
  retries only the failed releases when called again. A closed instance
  rejects new operations.
- Removed `TemporalService.deletion_impact`; deletion is handled entirely by
  `experiences.delete`.

- **Breaking:** `ReviewKnowledgeRequest` and the other human decisions take the
  authenticated `principal`; the free-text `reviewer` field is gone. Only a
  principal the access policy identifies as `human` may approve, reject,
  verify as a person or propose as a person, and the audit actor is that
  principal. The base `AccessPolicy` identifies nobody.
- **Breaking:** `EvidenceReport.withdrawn` is replaced by `excluded`, which
  names every record left out of the assessment and why. Confidence and policy
  decisions use exactly the evidence the report counts.
- **Breaking:** custom repositories must implement `find_any` and `page`.
  Records stored before this change lack the `occurred` index and are not
  loaded by learning runs; the package was unreleased, so no migration is
  provided.
- A human-authorship requirement rejects any model-derived provenance (a
  recorded model, model extraction or a model source), and model-derived
  evidence never counts as independent.
- Revising knowledge reassesses it when anything governance depends on changes
  (risk, volatility, dependencies, validity, expiry or policy), not only its
  claim or steps; active knowledge never keeps its status past a review its
  new policy requires.
- Pattern evidence is `verified` only when verification is established:
  human-verified or independently observed outcomes, or verified direct
  observations for experiences without an outcome. A low share of
  model-assisted evaluations is no longer enough.
- Lift and other one-sided comparisons use one-sided confidence bounds, and
  effectiveness reports the direction of an effect.
- Skills are removed or rejected when their source knowledge changes content,
  status or eligibility, open proposals are withdrawn, and every promotion
  retry re-validates its source. Knowledge that does not fit a complete skill
  is ineligible; skill text is never truncated.
- An orchestration idempotency key is bound to its request; reusing it for a
  different request raises `ConflictError`. Keyed runs hold a lease, so
  concurrent processes do not run the same key twice.
- Examples state outcome provenance explicitly, or attach verified
  observations, as the stricter verification rules require.

### Fixed

- Records declaring a `human` source could carry model-generated or
  model-extracted content, and a caller could record a decision under another
  person's name.
- Knowledge versions reused the artifact timestamp as their recording time, so
  `as_of` queries could return a version that did not yet exist. Every version
  now records when it entered the ledger.
- Knowledge synthesis and human proposals interrupted between writes could
  stay half-processed; retries now resume from the last completed transition
  without duplicate versions or audit events.
- Supersession wrote the two artifacts separately; it is now one atomic,
  revision-checked commit that rejects cycles, cross-scope and already
  superseded replacements.
- `experience.deleted` events were lost when the event sink failed; they are
  now persisted with the deletion and delivered at least once until
  acknowledged.
- A scope was marked reconciled with RetrievalLoom even when some entries
  failed to synchronize, so later retrievals never retried them.
- Trend detection stored R-squared as a success rate and derived binomial
  confidence from it.
- Evidence deduplication could keep a weaker or less severe duplicate, and
  confidence counted duplicates the assessment had removed.
- Two concurrent corrections of one experience could create two branches.
- A withdrawal racing a skill registration could orphan the skill in
  AGSkillManager.
- Learning runs read every experience, observation and outcome of a scope into
  memory before applying `max_records_per_run`.
- Deleting experiences now recomputes derived patterns from the surviving
  experiences, or retires them, in the same transaction. Retired patterns can no
  longer be synthesized, and evidence from deleted experiences no longer counts
  toward knowledge. Repeated and interrupted deletions are idempotent.
- Model rewording could add numbers or causal claims that the set-based check
  missed; the rejected wording now falls back to the deterministic claim with
  the reason recorded.
- A retried AGSkillManager registration whose reply was lost could register a
  skill twice.
- Threshold messages no longer round different values to the same text, as
  in "evidence strength 0.50 is below 0.50".
- `close()` marked the instance closed before every resource was released, so
  a failed release was never retried; it is now retried by the next `close()`.
- Deletion tombstones and audit events copied the free-text reason and the
  requesting principal, which could retain erased personal data.
- Production mode accepted custom repositories without knowing whether they
  were durable.
- Claim validation missed changed units and scale prefixes (`ppm` and `ppb`,
  `MHz` and `GHz`), percentage points, number words, substituted names and
  version identifiers, reversed comparisons and weakened conditions.
- A rejected model wording was logged with the problem text, which repeated
  words of the claim; logs now name only the kinds of problem, and the
  recorded reason is redacted.
- Two processes opening a new SQLite database at once could apply a migration
  twice, and a failed SQLite close could not be retried.
- The AGSkillManager gateway could start after `close()`, leaked its temporary
  directory when start failed, and could not retry a failed close.
- An owned RetrievalLoom engine could not be restarted after a failed start.

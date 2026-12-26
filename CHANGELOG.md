# Changelog

All notable changes to LearnWeave are documented in this file. The format is
based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.2] - 2026-12-26

### Fixed

- Discovery and deletion commit against a per-scope source revision and reread
  the history when experiences are ingested or deleted concurrently, so
  patterns are never published from a stale snapshot.
- Scheduled reassessment no longer fails on scopes larger than
  `limits.max_reassessment_records`: it continues in bounded batches with
  durable progress, and temporal review pages through the scope.
- Learning runs hold a per-scope lease in the repository, so hosts sharing
  PostgreSQL do not run learning in the same scope concurrently.
- Index reconciliation lists the active document ids in RetrievalLoom and
  compares them with authoritative knowledge: missing artifacts are indexed
  again, inactive knowledge is removed and unknown documents are purged
  (`ReconcileReport.foreign`). `verified` requires the listed ids to equal the
  active artifacts. `ReconcileIndexRequest(verify=True)` also re-indexes every
  active artifact. When the engine's access policy refuses `LIST_IDS`,
  reconciliation falls back to comparing document counts (`exact` is false).
- Source deletion purges affected knowledge from RetrievalLoom, erasing every
  stored generation instead of tombstoning it. A failed purge keeps the
  deletion unresolved and is listed in `DeletionImpact.index_erasure_pending`.
- Concurrent ingests classify the winning experience as a duplicate or conflict
  without discarding unrelated items in the losing batch.
- Truncated discovery no longer publishes unsupported pattern versions.
  Learning runs report incomplete discovery or index synchronization, and
  save stage progress while running.
- Corrections and verification changes invalidate dependent patterns; retrieval
  and governance block outdated pattern versions and unresolved deletion impacts.
- Comparison populations are tracked as pattern dependencies. Temporal detection
  computes rates without repeatedly comparing whole experience records.
- Critical contradictions prevent automatic activation and human approval, and
  explicit activation checks the current evidence.
- Evidence and its pending reassessment marker commit together. An interrupted
  reassessment blocks qualified retrieval until retried.
- SQLite rejects invalid or mismatched records and migrates unresolved deletion
  indexes. Startup must succeed before facade operations can access storage.
- External calls retry only when replay is safe and the failure is classified
  as transient. Usage thresholds use unrounded failure rates.

### Added

- An optional PostgreSQL repository for shared authoritative storage, with
  pooled connections, schema migrations and revision-checked transactions.
- `experiences.verify_erasure` returns an `ErasureReport` of what a deletion
  left behind in the repository, the RetrievalLoom index and event delivery,
  and names the copies it cannot verify.
- Schema migration 3 (SQLite) and 2 (PostgreSQL) index knowledge by `key`.
  Custom repositories must backfill this index before serving traffic.
- Observations can preserve an optional source `observed_at`, separate from
  the experience's `occurred_at` and the version's `recorded_at`.
- Requires RetrievalLoom 1.1.1 or later, for document id listing.
- Index writes send a RetrievalLoom appearance id per call, so a timed-out
  ingest is retried safely: documents already committed are replayed, not
  written twice.- `scripts.benchmark_learning` measures a synthetic SQLite learning workflow,
  including qualified retrieval and source deletion.

### Changed

- Updated the locked dependencies: RetrievalLoom 1.1.1 (with RapidFuzz 4 and
  qdrant-client 1.21), psycopg 3.3.11, and the test, lint and documentation
  tooling. Raised the minimum versions of the development tool groups.

## [0.2.1] - 2026-12-17

### Fixed

- Experience categories are serialized in sorted order, so an experience's
  content digest no longer depends on `PYTHONHASHSEED`. Before this, ingesting
  the same experience with two or more categories in another process could
  create a second copy, or report `CONFLICT` when it had an `external_id`.
  Experiences stored by 0.2.0 or earlier keep their original digest, so
  ingesting one of them again can still be reported as `CONFLICT` once, or
  stored once more when it has no `external_id`.

## [0.2.0] - 2026-12-17

### Added

- `DeleteExperiencesRequest.external_refs` deletes experiences by the
  `(source_id, external_id)` pair they were ingested with, so callers no longer
  rebuild LearnWeave's internal identifiers. `experience_ids` and
  `external_refs` can be combined; together they name 1 to 10,000 experiences.
- `knowledge.retrieve` adds a result warning naming the context attributes
  whose absence excluded knowledge as `unknown_applicability`.
- Governance guide: a recipe for a preference-specific policy.
- Agent Skills for coding agents: `learnweave` for adding LearnWeave to an
  application and `learnweave-extend` for writing detectors, repositories,
  access policies, event sinks and model providers, each with an offline
  setup or contract check and tested templates. Install them with
  `npx skills add smuniharish/learnweave`.

### Fixed

- Preference claims quote the stated preference and drop its trailing
  punctuation, instead of pasting a sentence into the middle of the claim.
- Deleting an experience rebuilds knowledge whose pattern was recomputed from
  the surviving experiences. The claim, evidence and confidence the reviewer
  sees are current and the knowledge can be approved immediately; before, the
  stale version could not be approved until the next learning run.
- The default RetrievalLoom engine is created without a reranker, so a default
  `LearnWeave()` no longer logs a `reranker_unavailable` warning when no
  reranking model is installed.
- An empty result from the default lexical engine carries a
  `retrieval lexical_only` warning that explains why and how to get semantic
  matching.

## [0.1.0] - 2026-12-17

### Added

- Initial `0.1.0` release of the `LearnWeave` facade, with an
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
- SQLite overwrites deleted content and clears its write-ahead log after a
  deletion, reducing remnants in free pages and log frames. If a reader holds
  the log open, clearing is retried on later writes and on close. Backups,
  snapshots, file systems and storage media are outside its reach; see the
  storage guide.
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
- `OutcomePolarity` and `Statistic.polarity`: statistics state whether a
  higher rate is beneficial (a success rate), harmful (a failure rate) or
  neutral. `EffectDirection` gains `higher`, `lower` and `incomparable`.
- `ClaimConfidence.sample_size` and `ClaimConfidence.uncompared_sample_size`
  report the observations behind a confidence value and those left out of a
  baseline comparison.
- `PatternStatus.PENDING_REASSESSMENT`, `DeletionImpact.pending_patterns` and
  `DeletedExperience.pending_patterns`: patterns whose surviving history is too
  large to reassess completely are held, unusable for synthesis, until a
  complete reassessment.
- `OperationLimits.max_reassessment_records` (default 1,000,000) bounds the
  surviving history read to reassess patterns after a deletion.
- `DiscoveryResult.complete` reports whether discovery read the whole history.
- `learnweave.integrations` exports the `ModelProvider` contract with
  `ModelRequest` and `ModelResponse`.
- Maintainer documentation is separated from user documentation, and the API
  reference states which names are stable, which are extension contracts and
  which are internal.

### Changed

- Dependencies updated against PyPI: `retrievalloom>=1.1.0`, `uv_build>=0.13.16`
  and the latest `hypothesis`, `ruff`, `pyrefly`, `zensical` and `transformers`.
  The container build uses `uv` 0.13.16.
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
- Learning-run stages are authorized with the principal that started the run.
- SQLite storage refuses to open where commits cannot be made durable, creates new
  database directories and files readable only by their owner on POSIX
  systems, and reports driver failures as `StorageError`. Both repositories
  raise `ClosedError` after `close()` instead of reopening.
- `LearnWeave.start()` and `close()` track each owned resource. Concurrent
  starts initialize once; a failed or cancelled start releases what it opened
  and can be retried; `close()` waits for an in-progress start, attempts every
  release even when one fails, is never interrupted midway by cancellation, and
  retries only the failed releases when called again. A closed instance
  rejects new operations.
- Deletion impact is handled entirely by `experiences.delete`.
- **Breaking:** `KnowledgeNamespace` and `LearningNamespace` are no longer
  exported from `learnweave`; use the `LearnWeave.knowledge` and
  `LearnWeave.learning` attributes. The classes behind facade attributes and
  the RetrievalLoom and chat-completions adapters are internal.
- **Breaking:** claim confidence compares each statistic only with its own
  baseline, combining several with a stratified test, and leaves statistics
  without a baseline out of a comparison. Stored pattern content now includes
  polarity, so existing patterns get a new version on the next discovery.
- `experiences.list` returns the newest matching experiences first and applies
  its time window, types, categories and limit while reading, instead of
  filtering a bounded read.
- **Breaking:** `ReviewKnowledgeRequest` and the other human decisions take the
  authenticated `principal`; the free-text `reviewer` field is gone. Only a
  principal the access policy identifies as `human` may approve, reject,
  verify as a person or propose as a person, and the audit actor is that
  principal. The base `AccessPolicy` identifies nobody.
- **Breaking:** `EvidenceReport.withdrawn` is replaced by `excluded`, which
  names every record left out of the assessment and why. Confidence and policy
  decisions use exactly the evidence the report counts.
- **Breaking:** custom repositories must implement `find_any` and `page`.
  Records stored before this change lack an index learning runs read and are
  not loaded by them; no migration is provided.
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
- An orchestration idempotency key is bound to its request; reusing it for a
  different request raises `ConflictError`. Keyed runs hold a lease, so
  concurrent processes do not run the same key twice.
- Examples state outcome provenance explicitly, or attach verified
  observations, as the stricter verification rules require.

### Removed

- **Breaking:** the skills capability and its AGSkillManager integration:
  the `skills` extra, `LearnWeave.skills`, the `learnweave.skills` package,
  `SkillsConfig`, `Action.PROMOTE`, `RunKind.SKILLS`, the promotion stages of
  learning runs, `SkillManagementDisabledError`, `SkillIntegrationError` and
  `OptionalDependencyError`. LearnWeave ends at governed, retrievable
  knowledge; turning knowledge into skills is left to the application.

### Fixed

- Deleting an experience beyond the first 1,000 supporting or contradicting
  references of a pattern did not find that pattern, so it kept counting the
  deleted experience. Pattern membership is now tracked completely in its own
  records, committed atomically with every pattern version, independently of
  the bounded `experience_ids` and `counter_experience_ids`. Patterns stored
  earlier are handled conservatively until they are next revised.
- A falsey repository, model provider, RetrievalLoom engine or HTTP client
  supplied by the caller was silently replaced by a default. Defaults are now
  created only when a component is omitted.
- Effectiveness, learning evaluation and the usage reassessment trigger mixed
  usage of every knowledge version. They now measure the current version;
  `EffectivenessRequest.version` reports on an earlier one, and
  `Effectiveness.artifact_version` names the version measured.
- The documentation stated that every example runs offline;
  `customer_support.py` uses a live endpoint when `LEARNWEAVE_LLM_*` is set.
- Internal implementation and release notes were published with the user
  documentation. They were removed from the site; contributor setup and
  testing remain under Contributing.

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
- Learning runs read every experience, observation and outcome of a scope into
  memory before applying `max_records_per_run`.
- Deleting experiences now recomputes derived patterns from the surviving
  experiences, or retires them, in the same transaction. Retired patterns can no
  longer be synthesized, and evidence from deleted experiences no longer counts
  toward knowledge. Repeated and interrupted deletions are idempotent.
- Model rewording could add numbers or causal claims that the set-based check
  missed; the rejected wording now falls back to the deterministic claim with
  the reason recorded.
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
- An owned RetrievalLoom engine could not be restarted after a failed start.
- Pattern reassessment after a deletion read only the newest
  `max_records_per_run` experiences, so older surviving evidence was ignored
  and a still-supported pattern could be revised or retired. It now reads the
  complete surviving history in pages, or marks the pattern pending when that
  history exceeds `max_reassessment_records`; a discovery limited by
  `max_records_per_run` no longer retires patterns.
- Claim confidence pooled observations from every statistic but baselines only
  from those that had one, comparing mismatched populations.
- A failure-rate pattern whose failure rate rose above its baseline was
  reported as an `improvement`; it is now a `deterioration`.
- `experiences.list` could silently omit matching experiences older than the
  bounded read.

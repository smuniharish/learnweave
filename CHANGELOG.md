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
- Documentation, ten scenario examples and a container image for offline
  validation.

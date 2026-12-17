# LearnWeave API

Every operation is a coroutine on a namespace of the `LearnWeave` instance and
takes exactly one request object. Every request has `scope` and an optional
`principal` (the caller your application authenticated).

## Contents

- [Construction](#construction)
- [Operations](#operations)
- [Inputs](#inputs)
- [Enumerations](#enumerations)
- [Errors](#errors)

## Construction

```python
from learnweave import Components, Deployment, LearnWeave, LearnWeaveConfig, Scope

lw = LearnWeave(LearnWeaveConfig(...), components=Components(...))
async with lw:  # or await lw.start() ... await lw.close()
    ...
```

`LearnWeaveConfig` sections, all in `learnweave.config`: `deployment`,
`storage` (`StorageConfig(path=...)`), `limits` (`OperationLimits`),
`detection` (`DetectionConfig`), `governance` (`GovernanceConfig`),
`temporal` (`TemporalConfig`), `retrieval` (`RetrievalConfig`) and `model`
(`ModelConfig`, or `ModelConfig.from_env()`). Configurations are immutable;
use `config.evolve(...)` to derive one.

`Components` fields, all optional: `repository`, `retrieval_engine` (a
RetrievalLoom engine), `model_provider`, `claim_entailment`, `clock` (returns
an aware `datetime`), `access_policy`, `event_sink` and `detectors` (replaces
the built-in set).

## Operations

Requests come from the module named in the heading unless a row says otherwise.

### `lw.experiences`: `learnweave.experiences`

| Method | Request | Returns |
| --- | --- | --- |
| `ingest` | `IngestExperiencesRequest(experiences=(ExperienceInput, ...))` | `IngestExperiencesResult`; per item `created`, `duplicate` or `conflict` |
| `correct` | `CorrectExperienceRequest` | `ExperienceView` |
| `record_observation` | `RecordObservationRequest` | `Observation` |
| `verify_observation` | `VerifyObservationRequest` | `Observation` |
| `record_outcome` | `RecordOutcomeRequest` | `Outcome` |
| `get` / `list` | `GetExperienceRequest` / `ListExperiencesRequest` | `ExperienceView` / tuple |
| `interpret` | `InterpretExperienceRequest` (needs a model) | `ExperienceInterpretation` |
| `delete` | `DeleteExperiencesRequest(experience_ids=..., external_refs=..., reason=DeletionReason)` | `DeletionImpact` |
| `deletion_events` | `DeletionEventsRequest` | tuple of `DeletionEvent` |
| `deliver_deletion_events` | `DeliverDeletionEventsRequest` | `DeliveryReport` |

### `lw.evidence`: `learnweave.evidence`

| Method | Request | Returns |
| --- | --- | --- |
| `record` | `RecordEvidenceRequest` | `RecordEvidenceResult` |
| `assess` | `AssessEvidenceRequest` | `EvidenceReport` |

### `lw.patterns`: `learnweave.intelligence`

| Method | Request | Returns |
| --- | --- | --- |
| `discover` | `DiscoverPatternsRequest` | `DiscoveryResult` |
| `get` / `list` / `history` | `GetPatternRequest` / `ListPatternsRequest` / `PatternHistoryRequest` | `Pattern` / tuple / tuple |
| `retire` | `RetirePatternRequest` | `Pattern` |
| `explain` | `ExplainPatternRequest` | `PatternExplanation` |

### `lw.learning`: `learnweave.learning` and `learnweave.orchestration`

| Method | Request | Returns |
| --- | --- | --- |
| `run` | `RunLearningRequest(idempotency_key=None, model_wording=False)` (orchestration) | `LearningRun` with `status` and `stages` |
| `get_run` / `runs` | `GetRunRequest` / `ListRunsRequest` (orchestration) | `LearningRun` / list |
| `synthesize` | `SynthesizeKnowledgeRequest` | `SynthesisResult` |
| `propose` | `ProposeKnowledgeRequest` | `KnowledgeArtifact` |
| `candidates` | `ListCandidatesRequest` | tuple of `KnowledgeCandidate` (`learnweave.knowledge`) |

### `lw.governance`: `learnweave.governance`

| Method | Request | Returns |
| --- | --- | --- |
| `review_queue` | `ReviewQueueRequest` | tuple of `KnowledgeArtifact` |
| `review` | `ReviewKnowledgeRequest(artifact_id, expected_version, decision=ReviewDecision, reason, activate=True)` | `KnowledgeArtifact` |
| `change` | `ChangeLifecycleRequest(artifact_id, action=LifecycleAction, actor, reason, expected_version)` | `KnowledgeArtifact` |
| `supersede` | `SupersedeKnowledgeRequest` | `KnowledgeArtifact` |
| `audit_trail` | `AuditTrailRequest` | tuple of `AuditEvent` (`learnweave.core`) |
| `review_summary` | `ReviewSummaryRequest` (model optional) | `ReviewSummary` |

### `lw.knowledge`: `learnweave.knowledge` and `learnweave.consumption`

| Method | Request | Returns |
| --- | --- | --- |
| `retrieve` | `RetrieveKnowledgeRequest(query, context={}, top_k=5, policy=ConsumerPolicy, at=None)` (consumption) | `RetrievedKnowledge` with `items`, `excluded`, `warnings` |
| `get` / `list` / `history` | `GetKnowledgeRequest` / `ListKnowledgeRequest` / `KnowledgeHistoryRequest` | `KnowledgeArtifact` / tuple / tuple |
| `as_of` | `KnowledgeAsOfRequest` | `KnowledgeArtifact` as it was at a time |
| `applicability` | `ApplicabilityRequest` | `ApplicabilityAssessment` |
| `reconcile_index` | `ReconcileIndexRequest` (consumption) | `ReconcileReport` |

### `lw.temporal`: `learnweave.temporal`

| Method | Request | Returns |
| --- | --- | --- |
| `freshness` | `FreshnessRequest` | `FreshnessAssessment` (`learnweave.knowledge`) |
| `due` | `DueReviewsRequest` | tuple of `DueReview` |
| `reassess` | `ReassessKnowledgeRequest` | `ReassessmentResult` |
| `history` | `ReassessmentHistoryRequest` | tuple of `Reassessment` |

### `lw.evaluation`: `learnweave.evaluation`

| Method | Request | Returns |
| --- | --- | --- |
| `record_usage` | `RecordUsageRequest(artifact_id, artifact_version, consumer, applied=True, outcome=UsageOutcome)` | `UsageRecorded` |
| `effectiveness` | `EffectivenessRequest(artifact_id, version=None)` | `Effectiveness` |
| `evaluate` | `EvaluateLearningRequest` | `LearningEvaluation` |

## Inputs

`ExperienceInput` (`learnweave.experiences`): `type`, `description`,
`occurred_at` (aware), `provenance` (required), plus optional `categories`,
`payload`, `context`, `external_id`, `actor_ref`, `execution_ref`, `steps`,
`observations` (`ObservationInput`), `outcome` (`OutcomeInput`) and
`metadata`.

`Provenance(source_id, source_kind=SourceKind)` (`learnweave.core`) says who or
what reported a record. Independent `source_id` values count toward evidence.

`OutcomeInput(status=OutcomeStatus, evaluator, provenance, ...)` records the
judged result of an experience.

`ObservationInput(category=ObservationCategory, description, values={}, verification=VerificationStatus.UNVERIFIED, ...)`
records one observation; `verified` observations weigh more as evidence.

`ConsumerPolicy` (`learnweave.consumption`): `knowledge_types`,
`min_confidence`, `min_evidence_strength`, `max_risk`, `require_fresh`,
`allow_unknown_applicability`.

## Enumerations

| Enumeration | Values |
| --- | --- |
| `ExperienceType` | `execution`, `interaction`, `observation`, `feedback`, `decision`, `experiment`, `recovery` |
| `OutcomeStatus` | `success`, `failure`, `partial`, `unknown`, `cancelled`, `not_applicable` |
| `SourceKind` | `human`, `agent`, `application`, `workflow`, `api`, `automation`, `tool`, `sensor`, `equipment`, `external_system`, `model`, `learnweave` |
| `KnowledgeType` | `declarative`, `procedural`, `strategic`, `behavioral`, `constraint`, `tool`, `failure`, `success`, `preference`, `coordination` |
| `KnowledgeStatus` | `candidate`, `assessed`, `pending_review`, `validated`, `active`, `suspended`, `retired`, `revoked`, `superseded`, `rejected` |
| `ReviewDecision` | `approve`, `reject`, `return` |
| `LifecycleAction` | `activate`, `suspend`, `reactivate`, `retire`, `revoke` |
| `UsageOutcome` | `success`, `failure`, `not_applicable` |
| `DeletionReason` | `data_subject_request`, `consent_withdrawn`, `retention_expired`, `incorrect_data`, `legal_requirement`, `security_incident`, `other` |
| `RunStatus` | `running`, `completed`, `partial`, `failed`, `cancelled` |
| `Action` | `read`, `write`, `learn`, `govern`, `delete`, `maintain` |

## Errors

All importable from `learnweave` and derived from `LearnWeaveError`:
`ConfigurationError`, `ClosedError`, `NotFoundError`, `ConflictError`,
`AccessDeniedError`, `InvalidRequestError`, `GovernanceError`,
`InvalidTransitionError`, `StorageError`, `OperationTimeoutError`, and the
`IntegrationError` subclasses `RetrievalIntegrationError` and
`ModelIntegrationError`, which carry `component` and `retryable`.

# Facade

`LearnWeave` is the entry point. Each of its attributes groups the operations
of one responsibility. Every operation is async and takes one validated
request object. `Components` replaces built-in infrastructure: storage, the
RetrievalLoom engine, the skill gateway or manager, a model provider, the
clock, an access policy, an event sink or the pattern detectors.

## Entry point

::: learnweave.LearnWeave
    options:
      show_attribute_values: false

::: learnweave.Components

::: learnweave.LifecycleState

## Operations

The attributes are part of the stable API; the classes that implement them
are not, so type against `LearnWeave` rather than importing them. Request and
result types are documented on the page of their responsibility.

### `experiences`

| Operation | Request | Returns |
| --- | --- | --- |
| `ingest` | `IngestExperiencesRequest` | `IngestExperiencesResult` |
| `correct` | `CorrectExperienceRequest` | `ExperienceView` |
| `record_observation` | `RecordObservationRequest` | `Observation` |
| `verify_observation` | `VerifyObservationRequest` | `Observation` |
| `record_outcome` | `RecordOutcomeRequest` | `Outcome` |
| `get` | `GetExperienceRequest` | `ExperienceView` |
| `list` | `ListExperiencesRequest` | experience views, newest first |
| `interpret` | `InterpretExperienceRequest` | `ExperienceInterpretation` |
| `delete` | `DeleteExperiencesRequest` | `DeletionImpact` |
| `deletion_events` | `DeletionEventsRequest` | `DeletionEvent` records |
| `deliver_deletion_events` | `DeliverDeletionEventsRequest` | `DeliveryReport` |

See [Experiences](experiences.md).

### `patterns`

| Operation | Request | Returns |
| --- | --- | --- |
| `discover` | `DiscoverPatternsRequest` | `DiscoveryResult` |
| `get` | `GetPatternRequest` | `Pattern` |
| `list` | `ListPatternsRequest` | patterns |
| `history` | `PatternHistoryRequest` | every version of a pattern |
| `retire` | `RetirePatternRequest` | `Pattern` |
| `explain` | `ExplainPatternRequest` | `PatternExplanation` |

See [Patterns](intelligence.md).

### `learning`

| Operation | Request | Returns |
| --- | --- | --- |
| `run` | `RunLearningRequest` | `LearningRun` |
| `get_run` | `GetRunRequest` | `LearningRun` |
| `runs` | `ListRunsRequest` | learning runs |
| `synthesize` | `SynthesizeKnowledgeRequest` | `SynthesisResult` |
| `propose` | `ProposeKnowledgeRequest` | `KnowledgeArtifact` |
| `candidates` | `ListCandidatesRequest` | `KnowledgeCandidate` records |

See [Knowledge and learning](knowledge.md) and [Orchestration](orchestration.md).

### `knowledge`

| Operation | Request | Returns |
| --- | --- | --- |
| `get` | `GetKnowledgeRequest` | `KnowledgeArtifact` |
| `history` | `KnowledgeHistoryRequest` | every version of an artifact |
| `as_of` | `KnowledgeAsOfRequest` | the version current at an instant |
| `list` | `ListKnowledgeRequest` | knowledge artifacts |
| `applicability` | `ApplicabilityRequest` | `ApplicabilityAssessment` |
| `retrieve` | `RetrieveKnowledgeRequest` | `RetrievedKnowledge` |
| `reconcile_index` | `ReconcileIndexRequest` | `ReconcileReport` |

See [Knowledge and learning](knowledge.md) and [Consumption](consumption.md).

### `evidence`

| Operation | Request | Returns |
| --- | --- | --- |
| `record` | `RecordEvidenceRequest` | `RecordEvidenceResult` |
| `assess` | `AssessEvidenceRequest` | `EvidenceReport` |

See [Evidence](evidence.md).

### `governance`

| Operation | Request | Returns |
| --- | --- | --- |
| `review_queue` | `ReviewQueueRequest` | knowledge awaiting review |
| `review` | `ReviewKnowledgeRequest` | `KnowledgeArtifact` |
| `change` | `ChangeLifecycleRequest` | `KnowledgeArtifact` |
| `supersede` | `SupersedeKnowledgeRequest` | `KnowledgeArtifact` |
| `audit_trail` | `AuditTrailRequest` | `AuditEvent` records |
| `review_summary` | `ReviewSummaryRequest` | `ReviewSummary` |

See [Governance](governance.md).

### `temporal`

| Operation | Request | Returns |
| --- | --- | --- |
| `freshness` | `FreshnessRequest` | `FreshnessAssessment` |
| `due` | `DueReviewsRequest` | `DueReview` records |
| `history` | `ReassessmentHistoryRequest` | `Reassessment` records |
| `reassess` | `ReassessKnowledgeRequest` | `ReassessmentResult` |

See [Temporal](temporal.md).

### `evaluation`

| Operation | Request | Returns |
| --- | --- | --- |
| `record_usage` | `RecordUsageRequest` | `UsageRecorded` |
| `effectiveness` | `EffectivenessRequest` | `Effectiveness` |
| `evaluate` | `EvaluateLearningRequest` | `LearningEvaluation` |

See [Evaluation](evaluation.md).

### `skills`

| Operation | Request | Returns |
| --- | --- | --- |
| `status` | `SkillCapabilityStatusRequest` | `SkillCapabilityStatus` |
| `eligibility` | `SkillEligibilityRequest` | `SkillEligibility` |
| `identify` | `IdentifyOpportunitiesRequest` | `SkillOpportunity` records |
| `opportunities` | `ListOpportunitiesRequest` | `SkillOpportunity` records |
| `propose` | `ProposeSkillRequest` | `SkillPromotionProposal` |
| `proposals` | `ListProposalsRequest` | `SkillPromotionProposal` records |
| `decide` | `DecideProposalRequest` | `SkillPromotionProposal` |
| `promote` | `PromoteSkillRequest` | `PromotionResult` |
| `links` | `ListSkillLinksRequest` | `SkillLink` records |
| `reconcile` | `ReconcileSkillsRequest` | `SkillReconcileReport` |

When skill management is disabled, the operations that create or change
skill state (`identify` unless opportunities are retained while disabled, `propose`, `decide`,
`promote` and `reconcile`) raise `SkillManagementDisabledError`; the read
operations keep working. See [Skills](skills.md).

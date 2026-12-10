# Core and storage

Shared domain types, the access policy and event sink extension points, and the
repository boundary with its in-memory and SQLite implementations. Import from
`learnweave.core` and `learnweave.repositories`.

## Core

::: learnweave.core.runtime.AccessCheck

::: learnweave.core.runtime.AccessGrant

::: learnweave.core.runtime.AccessPolicy

::: learnweave.core.runtime.Action

::: learnweave.core.runtime.AllowAllPolicy

::: learnweave.core.runtime.AuditEvent

::: learnweave.core.models.CollectionMethod

::: learnweave.core.models.Condition

::: learnweave.core.models.ConditionOperator

::: learnweave.core.runtime.DenyAllPolicy

::: learnweave.core.runtime.EventSink

::: learnweave.core.runtime.Identity

::: learnweave.core.runtime.LearnWeaveEvent

::: learnweave.core.models.ModelProvenance

::: learnweave.core.models.ModelValidation

::: learnweave.core.models.Provenance

::: learnweave.core.models.ProvenanceOrigin

::: learnweave.core.models.RiskLevel

::: learnweave.core.models.Scope

::: learnweave.core.runtime.ScopedAccessPolicy

::: learnweave.core.models.SourceKind

::: learnweave.core.models.Volatility

## Storage

::: learnweave.repositories.base.Delete

::: learnweave.repositories.base.Durability

::: learnweave.repositories.memory.InMemoryRepository

::: learnweave.repositories.base.Insert

::: learnweave.repositories.base.Put

::: learnweave.repositories.base.Repository

::: learnweave.repositories.sqlite.SQLiteRepository

::: learnweave.repositories.base.StoredRecord

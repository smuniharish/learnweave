# Design decisions

Each decision below records the problem, the alternatives considered, and why
the chosen approach fits LearnWeave better. The trade-offs are stated plainly.

## 1. A modular monolith, not services

**Context.** LearnWeave has nine domains, and their state is tightly
coupled. Activating knowledge touches evidence, governance, temporal state and the
retrieval index.

**Alternatives.** Separate services per domain; a plugin framework with
dynamically discovered domains.

**Decision.** One library with explicit capability boundaries, one runtime and
one store. Cross-domain operations are function calls within one commit.

**Trade-offs.** Domains cannot be scaled or deployed independently. Every
user who embeds LearnWeave gains transactional consistency, though, and avoids
distributed sagas, network failure modes, and a deployment topology for what is
fundamentally a library.

## 2. Immutable versions and an audit trail

**Context.** Knowledge must stay auditable. A reviewer must be able to see what
was believed, when, and why it changed.

**Alternatives.** Mutable rows with an updated-at column; full event sourcing
with projections.

**Decision.** Records are immutable. Corrections supersede, knowledge changes
create versions, and every lifecycle decision writes an audit event in the same
commit. Bitemporal fields separate when a claim holds (`valid_from`,
`valid_until`) from when LearnWeave recorded it (`recorded_at`).

**Trade-offs.** Storage grows with history, and retention is an explicit
operation rather than an overwrite. Unlike event sourcing, the current state is
read directly, so there are no projections to rebuild and replays cannot
diverge.

## 3. A small repository port with SQLite as the durable default

**Context.** LearnWeave must work without external infrastructure, yet survive
restarts and concurrent writers.

**Alternatives.** SQLAlchemy and Alembic over several relational backends;
requiring PostgreSQL; a document database.

**Decision.** A narrow repository contract of six operations (read by
identifier, look up by an indexed field, look up by any of several values of
an indexed field, page through an indexed field, commit a batch atomically,
list scopes) with two implementations: in-memory for tests, and a durable SQLite
repository with atomic transactions and versioned migrations. Records are
stored as validated documents with indexed lookup fields.

**Trade-offs.** SQLite serializes writers, which suits an embedded library but
not a high-write multi-node deployment. The port is deliberately narrow, so a
PostgreSQL implementation is a bounded piece of work rather than a framework
migration. An ORM would add a large dependency and a second schema language
without improving the domain model.

## 4. Separate trust signals instead of one score

**Context.** Single confidence scores hide why something is trusted, and they
let one strong signal mask a weak one.

**Alternatives.** One blended trust score; a learned ranking model.

**Decision.** Evidence strength, claim confidence, validation status, freshness,
applicability and operational effectiveness are separate values, each with its
own inputs. Policies combine them explicitly: governance requires strength and
sources, and consumers set minimums.

**Trade-offs.** Configuration has more knobs, and consumers must choose
thresholds. In return every decision is explainable, and a failing dimension is
named instead of averaged away.

## 5. Deterministic first, model as an advisor

**Context.** Language models are useful for reading unstructured text and
drafting prose, but they hallucinate and can be steered by injected content.

**Alternatives.** Model-driven synthesis and review; no model support at all.

**Decision.** Pattern detection, evidence weighting, governance and temporal
assessment are deterministic. Models draft interpretations, explanations,
wording and summaries through a provider-neutral port. Outputs are
schema-validated, untrusted input is quoted as data, and a model can never
create evidence or verification, nor change status. Every assisted operation
has a deterministic fallback.

**Trade-offs.** Some insights a model might find are not proposed
automatically. Results are reproducible and testable, and a model outage never
blocks learning.

## 6. Qualify after retrieval, not inside the index

**Context.** RetrievalLoom ranks well, but it does not know governance, temporal
validity or applicability, and an index can lag behind the store.

**Alternatives.** Push all eligibility filters into index metadata; keep a
second LearnWeave-side search; trust the index state.

**Decision.** Only active artifacts are indexed, but every hit is still
re-checked against the authoritative record. LearnWeave over-fetches by a
bounded factor to compensate for exclusions, and repairs stale entries it
encounters.

**Trade-offs.** Retrieval does slightly more work per query, and heavy
exclusion can return fewer than `top_k` items. In exchange, a stale index can
never make revoked knowledge usable, and RetrievalLoom remains the only
retrieval engine.

## 7. Knowledge is the product; skills are left to applications

**Context.** Turning validated procedures into executable skills needs a
skill format, a registry, versioning and publication, and each deployment
wants different ones. Carrying that lifecycle inside LearnWeave added a
dependency tree, a synchronization protocol and failure modes that had
nothing to do with deciding what is known.

**Alternatives.** A built-in skill capability with an optional manager; a
skill registry inside LearnWeave; a separate companion package.

**Decision.** LearnWeave ends at governed, retrievable knowledge. Procedural
artifacts keep their steps, conditions, evidence and history, and
`knowledge.changed` events report every version and status change, so an
application can build and withdraw skills from that state with the tools it
already uses.

**Trade-offs.** Applications that want skills write the translation
themselves. In exchange, learning has one fewer external dependency, no
second lifecycle to keep in step, and no state that could claim a skill
exists when it does not.

## 8. Native temporal intelligence

**Context.** Knowledge ages differently depending on its type and its
dependencies.

**Alternatives.** Delegate to a generic refresh or scheduling package; a single
global TTL.

**Decision.** Temporal profiles per knowledge type, separate review intervals,
explicit expiry, decay and event-driven invalidation, all implemented in the
temporal domain. They are driven by evidence, dependency changes, pattern drift,
usage outcomes, policy and people.

**Trade-offs.** LearnWeave does not schedule work itself. It reports what is
due, and the host decides when to run reviews. This keeps LearnWeave a library
and avoids competing with the host's scheduler.

## 9. One request object per operation

**Context.** Public APIs with positional parameters are hard to evolve and easy
to misuse.

**Alternatives.** Keyword arguments; builder objects.

**Decision.** Every public operation takes one validated, immutable request
model that carries the scope, principal and inputs. The facade exposes only
these operations, while internal hooks stay private.

**Trade-offs.** Calls are more verbose. Requests are validated at the boundary,
serializable for queues or logs, and can gain optional fields without breaking
callers.

## 10. Fixed learning plans, not a workflow engine

**Context.** Learning needs retries, timeouts, idempotency and resumption, but
LearnWeave is not an orchestration product.

**Alternatives.** Integrate a workflow engine; let callers compose stages.

**Decision.** Each run kind has a fixed plan of stages with dependencies.
Runs are serialized per scope, external calls are bounded by timeouts, retries
and a shared concurrency limit, and runs resume by idempotency key. Stage
failures are isolated.

**Trade-offs.** Custom pipelines require calling the domain operations
directly. The run behaviour is predictable and auditable, and it can be
embedded in any scheduler or queue the host already uses.

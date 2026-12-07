---
hide:
  - navigation
  - toc
---

<div class="lw-hero" markdown>

# LearnWeave

<p class="lw-tagline">A framework-agnostic experience-learning system that
transforms execution experience, feedback and validated evidence into reusable,
context-aware knowledge and capabilities.</p>

[Get started](getting-started/index.md){ .md-button .md-button--primary }
[Concepts](concepts/index.md){ .md-button }
[API reference](api/index.md){ .md-button }

</div>

## Why LearnWeave

Agents, people, workflows and machines repeat the same work every day. Most of
what they learn is lost, or it is captured as notes nobody trusts: a fix that
worked once, a guess that hardened into a rule, a runbook that quietly went out
of date.

LearnWeave treats knowledge as an **evidence-backed claim with context,
applicability, temporal validity, provenance and a history of reassessment**. It
records what happened, finds what recurs, proposes claims, weighs independent
evidence, puts people in charge of what becomes authoritative, and keeps
re-checking that knowledge as tools, suppliers and conditions change.

<div class="grid cards" markdown>

-   :material-database-clock-outline:{ .lg .middle } **Evidence, not anecdotes**

    ---

    Copies of one source are not independent evidence. Contradictions are kept.
    Evidence strength, confidence, validation, freshness, applicability and
    effectiveness stay separate signals.

-   :material-shield-check-outline:{ .lg .middle } **Governed by design**

    ---

    Nothing becomes active knowledge without passing policy, and by default a
    person. A model can draft wording; it can never create evidence or activate
    anything.

-   :material-timer-sand:{ .lg .middle } **Knowledge that ages honestly**

    ---

    Bitemporal history, review intervals, expiry and decay are independent.
    Evidence, change, drift, usage and time all trigger reassessment. Stale does
    not mean false.

-   :material-magnify-scan:{ .lg .middle } **Retrieval you can trust**

    ---

    RetrievalLoom ranks; LearnWeave decides. Every result is re-checked against
    the authoritative record, so a stale index never resurrects revoked
    knowledge.

-   :material-puzzle-outline:{ .lg .middle } **From knowledge to skills**

    ---

    Validated, repeatable procedures can be promoted to skills in AGSkillManager,
    with approval, idempotency and lifecycle synchronization.

-   :material-feather:{ .lg .middle } **No infrastructure required**

    ---

    One Python package, async-first, with in-memory or SQLite storage. No broker,
    vector database or graph database to operate.

</div>

![LearnWeave architecture](assets/diagrams/architecture-overview.png){ .diagram }

## What LearnWeave is not

LearnWeave is not an agent runtime, a model-training platform, a retrieval
engine, a vector database, a workflow engine or a skill-file generator. It uses
[RetrievalLoom](https://github.com/smuniharish/retrievalloom) for all retrieval
and [AGSkillManager](https://github.com/smuniharish/agskillmanager) for the skill
lifecycle, and stays the authority on what is known, how well, where and until
when.

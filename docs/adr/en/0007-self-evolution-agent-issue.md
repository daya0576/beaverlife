# ADR-0007: Self-Evolution

2026-12-25

## Context

Data sources, OS environments, and archive formats shift constantly, exposing gaps in ingestion workflows and parsers first during live ingestion and retrieval. However, a runtime failure may simply mean user preconditions are not ready yet, while a completed import may still hide degraded or skipped data; triggering on every error or relying on manual triage both creates noise and misses real facts.

## Decision

Self-evolution rules are injected into the external agent's context via the CLI `welcome` entry point rather than coupling Core ([ADR-0006](0006-core-extension-boundary.md)) to an issue tracker or code-editing pipeline. During ingestion (the primary stage) and retrieval, the agent triggers issue creation and downstream optimization only when it establishes **well-evidenced facts** or a clear capability gap; unmet user preconditions (such as an unfinished or encrypted device backup, wrong path, or missing credential) and unverified guesses do not trigger issues.

| Fact type | Verified evidence examples |
|---|---|
| Ingestion workflow mismatch | Preconditions are met yet a checkpoint rejects valid input, or guidance hints differ from actual OS paths and steps |
| Format or parsing gap | Unknown archive layouts or message types, or completed imports with undecoded blobs, missing fields, or unexpected duplicates |
| Retrieval or asset defect | Target records exist in L1 yet `search` misses them, or `get` fails to resolve an attachment ([ADR-0005](0005-minimal-agentic-consumption-search.md)) |
| Performance bottleneck | Abnormal import or query latency or resource use at a specific data scale, backed by measured counts and timing |
| Capability gap | Unsupported data sources, views, or filters; quote exact words when prompted by a user complaint |

## Evolution Loop

| Stage | Actor | Responsibility and boundary |
|---|---|---|
| Fact capture and issue filing | Live external agent | Verify facts and extract sanitized samples via `inspect` ([ADR-0004](0004-agentic-ingestion-state-machine.md)) or retrieval checks; once the user approves, file or append to an issue without modifying code in the live data session |
| Verification and optimization | Repository optimization workflow | Triggered by the issue: add regression tests from the sanitized sample, refine onboarding guidance, state checkpoints, or extension code, bump affected extension `version`, and open a change for review |
| Lossless local upgrade | Local kernel | After upgrading, `version` changes selectively recompute L1 and views from permanently preserved L0 ([ADR-0002](0002-layered-data-architecture.md), [ADR-0003](0003-microkernel-extension-architecture.md)) without re-importing raw data |

## Required Issue Fields

| Item | Description |
|---|---|
| Type | One of the fact categories above |
| Fact and expectation | Verified objective symptom, environment or coverage stats, and expected behavior |
| Evidence sample | Sanitized minimal reproduction sample from `inspect` ([ADR-0004](0004-agentic-ingestion-state-machine.md)) or live verification |
| Scope | Affected onboarding step, extension name and version, and source data |

Recurring facts append new evidence to the existing issue instead of creating duplicates. Issues default to the user's own repository.

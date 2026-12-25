# ADR-0004: Agentic Ingestion

Proposed, 2026-12-25

## Context

Ingestion often needs human steps such as login, authorization or exporting a zip, and it fails midway easily. Every source has different steps, and the product cannot handle every case for the user. Users already have capable agents.

## Decision

Each extension defines and controls its own state machine. The product exposes a set of standard tools to external agents, and the agent drives ingestion.

## Standard Tools

| Tool | Purpose |
|---|---|
| `list` | List all extensions and their current states |
| `status` | Show an extension's state, progress, what it needs, and what can be done next |
| `act` | Perform the next action, e.g. submit config, confirm an export, start a sync |
| `inspect` | Show failure reasons and a few sanitized samples |

## Standard States

Extensions may define their own states freely, but every state must belong to one of these categories so an agent can understand it without knowing the extension:

| Category | Meaning |
|---|---|
| `idle` | Not started or finished, waiting for the next run |
| `running` | In progress, no action needed |
| `waiting` | Waiting for input from a person or the agent |
| `failed` | Failed, needs diagnosis |

## Example: `wechat -> L0`

| Extension state | Category | Next step |
|---|---|---|
| Not configured | `waiting` | The agent guides the user to choose an export method |
| Waiting for zip | `waiting` | After the user exports, the agent confirms via `act` |
| Validating and storing | `running` | None |
| Done | `idle` | Starts again on the next sync |

Credentials and bulk data never pass through the agent: the agent only sees states and samples, and the extension writes data directly to L0.

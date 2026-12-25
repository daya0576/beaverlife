# ADR-0007: Self-Evolution

Draft, 2026-12-25

## Context

Data sources change, formats shift, and processing slows down. Humans cannot keep up with finding problems. Agents hit problems first during ingestion and use, and know the situation best.

## Decision

The system is self-evolving. Whenever an agent hits any problem or hears a user complain, it proactively suggests creating an issue; once the user agrees, the agent creates it automatically instead of changing code directly.

| Problem type | Examples |
|---|---|
| Data problem | missing fields, parse errors, duplicate data |
| Extension failure | an extension enters `failed` |
| Format change | an unknown format or field |
| Performance defect | slow sync, search timeouts, high resource usage |
| Missing capability | a data source or view is missing |
| User complaint | the user expresses frustration, e.g. "why can't it find this again" or "this is too slow"; quote the original words |

## An Issue Must Include

| Item | Description |
|---|---|
| Type | one of the types above |
| Symptom | what happened and what was expected |
| Sample | a sanitized sample that reproduces the problem |
| Scope | which extension and version, and which data is affected |

When the same problem happens again, it is appended to the existing issue instead of creating a new one. Issues are created in the user's own repository by default.

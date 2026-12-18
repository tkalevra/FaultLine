---
title: "FaultLine v2.4.7 — Dual-era MCP Streamable HTTP uplift (legacy GET SSE + modern GET 405)"
tagline: "One endpoint, two eras — legacy clients keep SSE; modern clients POST only"
date: 2026-12-18
version: v2.4.7
author: FaultLine engineering
---

## Overview

FaultLine v2.4.7 ships the dual-era MCP Streamable HTTP transport on the pre-production door (`http://192.168.40.10:8002/mcp`), validated against all seven transport checks plus the full functional smoke (ingest → `source_retained: true` + `document_id` → `cortex_recall` verbatim passage → declared-header uplift fires).

**Motivation:** Legacy-observed share of MCP Streamable HTTP is 0.73–0.80 [arXiv 2611.41880]. Legacy GET/SSE clients and modern POST-only clients share one endpoint. v2.4.7 keeps both working — legacy clients are not downgraded, modern clients get the POST-only contract.

## What shipped

### Dual-era MCP transport (`src/mcp/http_server.py`)

| Client behavior | Status | Content-Type | Behavior |
|-----------------|--------|--------------|----------|
| `GET /mcp` (legacy, no version header) | `200` | `text/event-stream` | Idle `: connected` keepalive stream (`Cache-Control: no-cache`, `X-Accel-Buffering: no`) |
| `GET /mcp` + `MCP-Protocol-Version: 2026-07-28` | `405` | `application/json` | `Allow: POST` — modern clients use POST only |
| `POST /mcp` modern (header + `_meta` consistent) | `200` | `application/json` | JSON-RPC, negotiated protocol version |
| `POST /mcp` legacy initialize (no header) | `200` | `application/json` | JSON-RPC, negotiated legacy version |
| `POST /mcp` notification (no `id`) | `202` | empty | Empty body |
| `POST /mcp` `Accept: text/event-stream` + ping | `200` | `text/event-stream` | Single `event: message`, then terminates |
| `POST /mcp` version header + `_meta` mismatch | `400` | `application/json` | `HeaderMismatch` (`_premise.ERROR_HEADER_MISMATCH`) |
| `POST /mcp` unsupported version | `400` | `application/json` | `ERROR_UNSUPPORTED_PROTOCOL_VERSION` + supported list |
| `DELETE /mcp` | `405` | `application/json` | Unchanged |
| `POST /mcp` `server/discover` | `200` | `application/json` | `supportedVersions` includes `2026-07-28` + legacy |

### Bug fix: `recall_memory` on agent train-mode seats (`saas/agent_mode.py`)

`recall_memory` was missing from `AGENT_MODE_TOOLS`, so agent seats in train mode (`ingest_enabled=True`) could not recall existing user memories — blocking cross-validation of new training against prior knowledge. Added `"recall_memory"` to the allow-list. Agents in train mode now have both lanes:

- `recall_memory` — recall existing user memories (to validate against)
- `cortex_recall` — recall ingested documents (cortex lane)

Serve mode (`ingest_enabled=False`) is unchanged: `recall_memory` is the sole allowed tool; all write/ingest tools and `cortex_recall` return `read_only: agent mode: serve (ingest disabled)`.

### Pre-production validation (Portainer stack 55, image `38c8f8f44507`)

All seven transport checks passed against `http://192.168.40.10:8002/mcp` from outside truenas:

| # | Check | Status |
|---|-------|--------|
| 1 | GET /mcp legacy → 200 `text/event-stream` (`: connected`) | PASS |
| 2 | GET /mcp + `MCP-Protocol-Version: 2026-07-28` → 405 `Allow: POST` | PASS |
| 3 | POST modern (header + `_meta` consistent) → 200 JSON-RPC | PASS |
| 4 | POST legacy initialize (no header) → 200 JSON-RPC | PASS |
| 5 | POST notification (no `id`) → 202 empty | PASS |
| 6 | POST `Accept: text/event-stream` + ping → 200 single-event terminate | PASS |
| 7 | POST `server/discover` → 200 `supportedVersions` (2026-07-28 + legacy) | PASS |

Full functional smoke also passed (10/10) on both agent and standard seats: ingest with `source_retained: true` / content hash / `document_id`; `cortex_recall` verbatim passage + document ID; declared-header uplift fires; `recall_memory` present on standard seat, blocked on agent seat in serve mode; `cortex_remember`/`cortex_wsearch`/`cortex_discover` functional on agent train seat.

Per-seat reporting/ledgering intact (`usage_gauges` / `usage_counters` per seat: agent `memories_kept`=21, standard `memories_kept`=6).

### Security scan

Semgrep (`semgrep/semgrep:latest`) on all 10 changed files: 11 findings (1 ERROR pre-existing SQL pattern, 10 WARNINGs pre-existing cleartext-HTTP / dynamic-URL patterns for internal LAN communication). No new issues introduced by this change set. CodeQL container initialized a skeleton database but cannot extract Python source from non-pip-installable code (requires traced pip build) — semgrep is the appropriate scanner for this change set.

SAAS_MODE=1 confirmed on both `faultline-api` and `faultline-mcp` containers; all SAAS security keys configured (`SAAS_LLM_CRED_KEY`, `SAAS_OPERATOR_KEY`, `SAAS_SESSION_SECRET`, `MCP_API_KEY`, `SAAS_LLM_ALLOWED_EGRESS=192.168.40.0/24`).

## Rollback

Rollback tag `faultline-wgm:rollback-pre-dualera-20261217` set on the pre-change image (`c9ce3308127d`) before deploy.

## Deployment

- Pre-prod (truenas, Portainer stack 55): image `faultline-wgm:latest = 38c8f8f44507`, containers `faultline-api`/`faultline-mcp` healthy.
- Production: pending go-ahead. Deploy path is `scripts/deploy-to-production.sh` → `/opt/faultline/docker-compose.yml` on `faultline-prod` (NOT Portainer, NOT `docker save`/`docker load`). Prod gates (pg_dump + sha256 + off-host copy + tested restore + rollback tag on old image) must complete before any redeploy.

## Hard rule

Prod only after preprod passes both gates (transport 7/7 + full functional smoke). Preprod passed both. Prod pending explicit approval.

## Scrub note

Local infra secrets (API keys) and personal details remain in Cortex internally; not published here. No hostnames, IPs, seat UUIDs, account IDs, or paths with usernames appear in this entry beyond what is required for operational traceability of the deployed artifact.

---
*Release v2.4.7 — dual-era MCP Streamable HTTP uplift. Legacy clients keep SSE; modern clients POST only.*

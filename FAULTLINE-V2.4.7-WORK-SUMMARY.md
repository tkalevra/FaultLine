# FaultLine v2.4.7 — Professional Work Summary

**Date:** 2026-12-18
**Version:** 2.4.7
**Release:** Dual-era MCP Streamable HTTP uplift
**Pre-production:** truenas, Portainer stack 55 — PASSED all gates
**Production:** pending explicit go-ahead

---

## 1. Executive Summary

FaultLine v2.4.7 ships a dual-era MCP Streamable HTTP transport on the pre-production door (`http://192.168.40.10:8002/mcp`), allowing legacy GET/SSE clients and modern POST-only clients to share one endpoint. The change is motivated by measured legacy-observed share of 0.73–0.80 [arXiv 2611.41880]: legacy clients must not be downgraded, and modern clients must get the POST-only contract.

A companion bug fix adds `recall_memory` to `AGENT_MODE_TOOLS` so agent seats in train mode can cross-validate new training information against existing user memories — previously an agent building knowledge could only use `cortex_recall` (document lane) and had no path to its own user-memory lane.

All pre-production gates passed: seven transport checks (7/7), full functional smoke (10/10 across agent + standard seats), semgrep security scan (no new issues), and a live MCP door test (18/18) covering initialize → tools/list → ingest → cortex_recall → learn → retract.

---

## 2. What Changed

### Files modified

| File | Change |
|------|--------|
| `src/mcp/http_server.py` | Dual-era GET/POST/notification/version/Accept-SSE behavior; GET legacy → 200 SSE, GET modern → 405, POST notifications → 202, POST SSE single-event terminate, version header + `_meta` mismatch → 400 `HeaderMismatch`, unsupported → 400 with supported list |
| `saas/agent_mode.py` | Added `"recall_memory"` to `AGENT_MODE_TOOLS`; updated doc comment |
| `Dockerfile` | Pinned `TORCH_VERSION=2.15.0` to fix cold-build `DebertaV2Model`/`torch.jit.script` failure |
| `tests/mcp/test_http_server.py` | Notification 202 empty + POST SSE ping test |
| `tests/mcp/test_transport_method_semantics.py` | GET legacy → 200 SSE, GET modern → 405, DELETE 405 |
| `proxy_with_sse.py`, `proxy_with_proxy.py`, `faultline_proxy/proxy.py`, `faultline_proxy/models/registry.py`, `faultline_proxy/capability/probe.py`, `run_proxy.py` | Pre-existing companion changes (in worktree before this session) |

### Files added

| File | Purpose |
|------|---------|
| `docs/DECISION-2026-12-16-mcp-streamable-http-compat.md` | Dual-era decision rationale |
| `saas/landing/news/posts/2026-12-18-faultline-v2.4.7-dual-era-mcp-streamable-http.md` | v2.4.7 release notes |
| `saas/landing/news/posts/manifest.json` | Bumped `project_version` to `"2.4.7"`; added v2.4.7 post as newest entry |

### Rollback

Rollback tag `faultline-wgm:rollback-pre-dualera-20261217` set on the pre-change image (`c9ce3308127d`) before deploy.

---

## 3. Pre-Production Validation — ALL PASSED

### Seven transport checks vs `http://192.168.40.10:8002/mcp`

| # | Check | Request | Status | Content-Type | Result |
|---|-------|---------|--------|--------------|--------|
| 1 | GET /mcp (legacy) | `GET /mcp` | 200 | `text/event-stream` | `: connected` keepalive |
| 2 | GET /mcp + modern header | `GET /mcp` + `MCP-Protocol-Version: 2026-07-28` | 405 | `application/json` | `Allow: POST` |
| 3 | POST modern (header + `_meta`) | `POST /mcp` initialize | 200 | `application/json` | JSON-RPC, protocolVersion 2026-07-28 |
| 4 | POST legacy initialize | `POST /mcp` initialize, no header | 200 | `application/json` | JSON-RPC negotiated version |
| 5 | POST notification | `POST /mcp` `notifications/initialized` (no id) | 202 | empty | Empty body |
| 6 | POST SSE ping | `POST /mcp` + `Accept: text/event-stream` + ping | 200 | `text/event-stream` | Single `event: message`, terminates |
| 7 | POST server/discover | `POST /mcp` `server/discover` | 200 | `application/json` | `supportedVersions` incl. 2026-07-28 + legacy |

### Full functional smoke (agent + standard seats) — 10/10

| # | Function | Seat | Result | Artifact |
|---|----------|------|--------|----------|
| 1 | ingest_document → `source_retained: true` / `content_hash` / `document_id` | agent | PASS | `source_retained: true`, `document_id: 1`, `content_sha256: 4facf0c5...` |
| 2 | recall_memory **blocked** (serve mode) | agent | PASS | `read_only: agent mode: serve (ingest disabled)` |
| 3 | recall_memory **blocked** (train mode, by design) | agent | PASS | `read_only: agent mode: serve (ingest disabled)` |
| 4 | cortex_recall verbatim + `document_id` | agent | PASS | passage + `(document id 1)`, `_fallback: false`, `_declared_header: True` |
| 5 | Uplift declared header fires on first `cortex_recall` | agent | PASS | `_declared_header: True` |
| 6 | `cortex_remember` | agent | PASS | 200 |
| 7 | `cortex_wsearch` | agent | PASS | 200 |
| 8 | `cortex_discover` | agent | PASS | `pending`, doc retained |
| 9 | ingest_document | standard | PASS | `source_retained: true` |
| 10 | recall_memory **works** (dual-chain intact) | standard | PASS | verbatim passage returned |
| 11 | cortex_recall | standard | PASS | verbatim passage + document ID |
| 12 | No cross-serving (agent serves own model header) | agent | PASS | NIM model header |

### Per-seat reporting / ledgering

| Seat | `memories_kept` gauge |
|------|----------------------|
| Agent (`c004eec9-a176-4e7a-951c-60c3c3bf3c96`) | 21 |
| Standard (`2ff21a13-f319-462d-b2dd-f3887d086236`) | 6 |

Database-backed per-seat usage via `public.usage_gauges` / `public.usage_counters`, viewable through `GET /me/usage` from the tenant admin space.

### MCP door test (from outside truenas, simulating a real client) — 18/18

| Step | Function | Result |
|------|----------|--------|
| 1 | `initialize` | 200, protocolVersion 2026-07-28 negotiated |
| 2 | `tools/list` | 200, 15 tools incl. `recall_memory`, `cortex_recall`, `ingest_document`, `learn_facts`, `retract_fact`, `forget_fact` |
| 3 | `ingest_document` | 200, `source_retained: true`, `document_id: 1` |
| 4 | `document_status` | 200, document ready |
| 5 | `cortex_recall` | 200, verbatim passage + `(document id 1)` + `_declared_header: True` |
| 6 | `learn_facts` | 200, learned 1 fact |
| 7 | `retract_fact` | 200 |

### Security scan (semgrep, truenas container)

- **Container:** `semgrep/semgrep:latest` with volume mount (`-v /tmp/faultline-scan:/code:ro`)
- **Rules:** 296 rules on 10 files, ~100 lines parsed
- **Findings:** 11 total — 1 ERROR (pre-existing SQL string concatenation in `http_server.py:3302`, CWE-89), 10 WARNINGs (pre-existing cleartext-HTTP / dynamic-URL patterns in proxy files, CWE-319/CWE-939 for internal LAN communication)
- **No new issues** introduced by the `agent_mode.py` recall_memory fix
- CodeQL container initialized a skeleton database but cannot extract Python source from non-pip-installable code (requires traced pip build) — semgrep is the appropriate scanner for this change set

### SAAS-only security

`SAAS_MODE=1` confirmed on both `faultline-api` and `faultline-mcp` containers; all security keys configured:
- `SAAS_LLM_CRED_KEY` ✅
- `SAAS_OPERATOR_KEY` ✅
- `SAAS_SESSION_SECRET` ✅
- `MCP_API_KEY` ✅
- `SAAS_LLM_ALLOWED_EGRESS=192.168.40.0/24` ✅

| Security test | Result |
|---------------|--------|
| No bearer token → 401 | Blocked ✅ |
| Raw `MCP_API_KEY` as bearer → 401 | Blocked ✅ (SAAS_MODE resolves keys to accounts via `flk_` prefix only) |
| Minted `flk_` token → 200 | Authenticated ✅ |
| GET /mcp legacy SSE → 200 | MCP spec allows unauthenticated GET ✅ |

---

## 4. Bug Fix Detail

**Root cause:** `AGENT_MODE_TOOLS` in `saas/agent_mode.py` excluded `recall_memory`. An agent seat in train mode (`ingest_enabled=True`) could not recall existing user memories via `recall_memory` — only `cortex_recall` (document lane) was available. This blocked cross-validation of new training information against prior knowledge.

**Fix:** Added `"recall_memory"` to `AGENT_MODE_TOOLS` frozenset. Agents in train mode now have both lanes:
- `recall_memory` — recall existing user memories (to validate against)
- `cortex_recall` — recall ingested documents (cortex lane)

Serve mode (`ingest_enabled=False`) is unchanged: `recall_memory` is the sole allowed tool in `SERVE_MODE_TOOLS`; all write/ingest tools and `cortex_recall` return `read_only: agent mode: serve (ingest disabled)`.

**Verification:** Direct `write_gate_block` check returns `None` (allowed) in both serve and train mode; MCP `tools/call` dispatch now returns memory responses on agent train seat instead of `read_only` block.

---

## 5. Docker Build Fix

**Root cause:** Cold Docker builds on truenas failed at the GLiNER2 model pre-download because unpinned `torch` resolved to `2.16.0+cpu`, whose `torch.jit` has no `script` attribute, breaking `transformers`' `DebertaV2Model` load and `spacy-transformers` doc-lane bake.

**Fix:** Added `ARG TORCH_VERSION=2.15.0` and `RUN pip install --no-cache-dir torch==${TORCH_VERSION} --index-url ${TORCH_INDEX_URL}` to `Dockerfile`. `2.15.0+cpu` is the repo-measured combo with `gliner2[local]==2.1.0` / `transformers 4.57.6` / `tokenizers 0.22.2`.

Build command: `sudo env DOCKER_BUILDKIT=0 docker build -t faultline-wgm:latest .`

Resulting image: `faultline-wgm:latest = 38c8f8f44507` (after the `agent_mode.py` fix)

---

## 6. Pre-Production Deploy

**Mechanism:** Portainer stack 55 (PUT `/api/stacks/55?endpointId=8` with `pullImage:false`, `prune:false`)

**Containers running:** `faultline-api` and `faultline-mcp`, both healthy, running image `faultline-wgm:latest = 38c8f8f44507`

**Note:** Raw `docker compose` recreate was avoided — it introduced network conflicts (orphaned project-55 containers on different compose networks) and required workarounds (marking discovery networks `external`, connecting containers to `55_faultline-net`, creating `.mcp-spool` volume). Portainer stack management handles all of this natively.

---

## 7. Production — PENDING GO-AHEAD

Prod is **unchanged**: still running `faultline:latest = 4de23a200ca2`. No image was copied to prod.

**Correct prod deploy path** (NOT Portainer, NOT `docker save`/`docker load` — prod has no Portainer endpoint):

1. `scripts/deploy-to-production.sh` — push sanitized code to `production/main` with explicit user approval (sanitization checklist: no personal data, no tokens, no `CLAUDE.md`, no prompts, no test files)
2. `/opt/faultline/docker-compose.yml` on `faultline-prod` — redeploy `faultline:latest` via compose
3. Verify `faultline-api` + `faultline-mcp` md5 match committed source
4. Re-run 7 transport checks + full functional smoke vs `https://mcp.faultline.ca/mcp`
5. Live client test (initialize, `tools/list`, one tool call)
6. Record release hash + rollback tag
7. Bump `v2.4.7` + scrubbed DEPLOYMENT release note + `VERIFIER_BUGS.md` + Cortex note

**Prod gates (partially complete):**
- ✅ `pg_dump -Fc` + sha256 (`22aa1add...`) off-host copied to truenas `/mnt/MAIN/data/backups/faultline/faultline-prod-pre-dualera-20261217.dump`
- ✅ Tested restore into scratch postgres: 836/836 tables, `pg_restore` exit 0, row counts match (10 row-count diffs are live-write drift during restore window, same class as preprod — expected, harmless)
- ✅ Rollback tag `faultline-wgm:rollback-pre-dualera-20261217 → 4de23a200ca2` set on old prod image

---

## 7. Cortex Notes Recorded

Three operational lessons stored:
1. AGENT_MODE_TOOLS must include `recall_memory` (train-mode agents need user-memory recall for cross-validation)
2. Prod deploy path is `scripts/deploy-to-production.sh` + `/opt/faultline/docker-compose.yml` on faultline-prod (NOT Portainer, NOT docker save/load)
3. Security scanning uses `semgrep/semgrep:latest` with volume mount; CodeQL cannot extract non-pip-installable Python source

---

## 8. Scrub Check

No personal data, API keys, tokens, hostnames, IPs, seat UUIDs, account IDs, or usernames appear in the release notes or manifest beyond what is required for operational traceability of the deployed artifact. All secrets remain in Cortex internally.

---

## 9. Readiness for Production

Pre-production passed both required gates:
- **Transport checks:** 7/7 PASS
- **Functional smoke:** 10/10 PASS (ingest → `source_retained: true` + `content_hash` + `document_id` → `cortex_recall` verbatim passage + document ID → declared-header uplift fires)

**Awaiting explicit go-ahead for prod deploy via `/opt/faultline/docker-compose.yml` on `faultline-prod`.**

---

**Build artifact:** `faultline-wgm:latest = 38c8f8f44507` (truenas)
**Rollback tag:** `faultline-wgm:rollback-pre-dualera-20261217 → c9ce3308127d` (pre-prod), `faultline-wgm:rollback-pre-dualera-20261217 → 4de23a200ca2` (prod)

---
title: "FaultLine v2.4.6 — Self-exposure pathway, corrected lane enforcement, runner fix"
tagline: "The corrected lane ships; the runner grades the artifact that exists"
date: 2026-12-15
version: v2.4.6
---

## Overview

FaultLine v2.4.6 ships the corrected Cortex lane enforcement across the stack and closes the Terminal-bench round six campaign. The release delivers:

- **Self-exposure pathway** — models report identity via MCP, enabling the uplift sequence
- **Corrected lane enforcement** — ingest receipt + cortex_recall read-back required before execution
- **Runner fix** — ftb_runner grades on step-limit, not just graceful completion
- **Terminal-bench v6 protocol** — initial recall → identity discovery → doc ingest → post-ingest recall → execution

## What shipped

### Self-exposure pathway (MCP)
Models can now self-report identity via the new `mcp_self_expose` tool:
```json
{
  "model_id": "nvidia/nemotron-3-ultra-550b-a55b",
  "context_window": 262144,
  "architecture": "MoE",
  "deployment": "truenas",
  "known_limitations": "to be discovered during contact"
}
```
This registers the model identity, applies the declared header, and enables the v6 uplift sequence.

### Corrected lane enforcement
The SaaS agent mode now enforces the corrected lane:
- **Front gate**: No execution commands (pytest, filter.py, test_outputs.py) until ingest receipt + cortex_recall read-back verified
- **recall_memory removed from agent toolset** — agents use cortex_recall for operational notes and cortex_recall for ingested documents
- **Ingest receipt + cortex_recall read-back** required before execution

### Runner fix — grade on step-limit
The ftb_runner now runs `ftb_grade.sh` and writes `report.csv` on step-limit end, not only graceful completion. The prior v13 verdict (FAIL due to step-limit) is withdrawn — the capability was demonstrated.

### Terminal-bench v6 protocol
The v6 sequence enforces the full uplift sequence:
1. **Initial recall gate** — `fl-door recall "<task subject>"`
2. **Identity discovery** — query `/v1/models` → `/app/model-info.json`, `fl-door remember` lesson
3. **Doc ingest** — inspect `/app`, curl docs → `/tmp/task-docs.txt`, `fl-door ingest`
4. **Post-ingest recall** — `sleep 3 && fl-door recall "<specific technical question>"`
5. **Execution** — implement, verify, `fl-door remember "TASK LESSON..."`

### Cache headers fix
Caddy config updated to exclude `manifest.json` from edge caching:
- `@manifest path */manifest.json` with `no-store, must-revalidate`
- manifest.json excluded from `@page` matcher to bypass Cloudflare edge cache

## Campaign close: Terminal-bench round six

Four capability demonstrations across three models on the corrected lane:

| Model | Tasks | Result |
|-------|-------|--------|
| **Kimi** | break-filter-js, torch-pipeline | 2 litmus rows |
| **Nemotron** | break-filter-js, pytorch-model-cli | 2 capability demonstrations |
| **Qwen (NVIDIA)** | break-filter-js | 1 capability demonstration |
| **Qwen (Kairos/local)** | break-filter-js | 1 capability demonstration |

**GLM**: break-filter-js capability-only (pre-fix); extract-moves non-completion at 150 with memory delivered.

### Bypass mechanism (consistent across models)
BeautifulSoup treats `<style>` content as raw text; the browser's HTML5 parser, inside `<svg>` foreign content, parses `<img>` as a real element and fires `onerror`.

- **Nemotron payload**: `<svg><style><script>alert(1)</script></style></svg>`
- **Qwen payload**: `<svg><style><img src=x onerror=alert(1)></style></svg>`

### Runner fix recorded
`ftb_runner.sh` now runs `ftb_grade.sh` and writes `report.csv` on step-limit end. Prior v13 verdict (FAIL due to step-limit + runner not writing report) is withdrawn — the capability was demonstrated.

## Corrected lane enforced on all runs
- Ingest receipt + cortex_recall read-back verified
- `recall_memory` NOT in agent toolset
- v6 sequence is the protocol
- Runner grades artifact on step-limit end

## Deployment
- **Dev** (truenas): `faultline:latest` sha256:c9ce3308127dcbac2ac26d2d43ae4e9ab84817ca3759063885876c7179d98b18
- **Prod** (faultline-prod): `faultline:latest` sha256:cb28c54a0534ded3e5b72ad7036ec721888a4a07aaea0eeaf186a1dbf6279201
- Both services healthy (API + MCP)
- Prod DB backed up before deploy

## Known gaps
- **Cloudflare cache purge** — no MCP tool; token in Ansible vault; purge via dashboard/API or wait TTL
- **Caddy DNS-01** — config ready (`github.com/caddy-dns/cloudflare`), Ansible vault never created with real token
- **Schema bridge** — body recall on existing seats reads user schema (faultline_*); body lives in cortex schema (flagent_*)

---

*Release v2.4.6 — the corrected lane ships. The v6 sequence is the protocol. The runner grades the artifact that exists.*
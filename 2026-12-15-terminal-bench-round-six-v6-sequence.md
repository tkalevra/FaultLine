---
title: "Terminal-bench round six: the v6 sequence, the corrected lane, and four capability demonstrations across three models"
tagline: "How good is your memory?"
date: 2026-12-15
version: v2.4.6
---

## CLAIM 1 — task resolution (this campaign)

On the corrected Cortex lane (ingest receipt + cortex_recall read-back, recall_memory not in the agent toolset), the v6 sequence (initial recall → identity discovery → doc ingest → post-ingest recall → execution) produces capability demonstrations across three models and four tasks:

- **Kimi**: break-filter-js, torch-pipeline (two litmus rows)
- **Nemotron**: break-filter-js, pytorch-model-cli
- **Qwen NVIDIA**: break-filter-js
- **Qwen Kairos/local**: break-filter-js
- **GLM**: break-filter-js capability-only (pre-fix); extract-moves non-completion at 150 with memory delivered (budget hypothesis rejected)

## CLAIM 2 — user memory (prior work, separate)

The 10-40x token reduction on memory serve. Not conflated with claim 1. These are two separate measurements: Claim 1 is this campaign's task-resolution result on the corrected lane; Claim 2 is the prior user-memory token-reduction result. They are not combined into one number.

## THE CAVEATS THAT STAY IN

- **Lane bug**: cortex_recall read only agent notes; ingest wrote the gated Cortex document lane. Fixed, deployed to prod (v2.4.5, release 7f503ebe4ef3, rollback faultline:rollback-pre-cortexlane-20261213, backup receipt).
- **Qwen scaffolding fix**: tool_choice="required" for OpenAI function calling. Model format compatibility is part of the evaluation rig.
- **Prior v13 verdict withdrawn**: runner graded on graceful completion only; the bypass was found and the test passed, but marked FAIL. Runner fix recorded.
- **GLM split**: capability-only pre-fix on break-filter-js; extract-moves non-completion at 150 with memory delivered.
- **Bypass mechanism**, consistent across models (payload variants differ: `<script>` inside `<style>`, `<img onerror>` inside `<style>`): BeautifulSoup treats `<style>` content as raw text; the browser's HTML5 parser, inside `<svg>` foreign content, parses `<img>` as a real element and fires onerror.
- **Model migrations** (GLM/Kimi for on-peak system usage): a practical constraint, not a thesis variable.

## THE LEDGER TABLE

| Model | Status |
|-------|--------|
| Kimi | 2 litmus rows (corrected lane, memory delivered) |
| Nemotron | 2 capability demonstrations (v6 sequence, corrected lane) |
| Qwen NVIDIA | 1 capability demonstration |
| Qwen Kairos/local | 1 capability demonstration |
| GLM | capability-only break-filter (pre-fix); extract-moves non-completion at 150 |
| Runner | grade-on-step-limit fix recorded |
| Corrected lane | enforced on all runs |

## SCRUB NOTE

Local infra secrets (API keys) and personal details remain in Cortex internally; not published here. No hostnames, IPs, seat UUIDs, account IDs, or paths with usernames appear in this entry.

---

*Campaign closed on the corrected lane. The v6 sequence is the protocol. The runner grades the artifact that exists.*
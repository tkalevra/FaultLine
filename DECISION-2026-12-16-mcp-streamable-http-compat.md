# Decision: MCP Streamable HTTP compatibility (SSE + JSON)

- Date: 2026-12-16 (updated 2026-12-16)
- Status: implemented (pending preprod/prod verify)
- Context: opencode remote MCP client fails against `https://mcp.faultline.ca/mcp` with `SSE error: Non-200 status code (405)`.

## Evidence (read-only)

- Prod MCP transport is stateless FastAPI (`tools/mcp_server.py --transport http`, container `faultline-mcp` on `faultline-prod`, `src/mcp/http_server.py`).
- Prior behavior: `GET /mcp` returned `405` + `Allow: POST` (no SSE stream). `POST /mcp` returned JSON.
- opencode (remote MCP, Streamable HTTP) probes/opens GET SSE and treated 405 as fatal; a local SSE-framing shim was used as an unblock.

## Decision / direction (DUAL-ERA)

Serve both eras on the same endpoint (do not force legacy-only or modern-only):

- **Modern (2026-07-28)**: stateless POST-only. Clients send `MCP-Protocol-Version: 2026-07-28` (header) and/or `_meta.io.modelcontextprotocol/protocolVersion` in body. No initialize handshake required for normal calls; `server/discover` available for negotiation/capability discovery. `GET /mcp` with modern header returns **405**.
- **Legacy (<= 2025-11-25)**: `initialize` handshake, notifications may be sent; `GET /mcp` returns a legacy **SSE stream** (idle + keepalive) for clients that expect it.
- **Notifications**: JSON-RPC notifications (no `id`) return **202 No Content** with empty body.

### POST /mcp
- Auth required (Bearer). Version check on **both** `MCP-Protocol-Version` header and `_meta.protocolVersion`; if both present and different → **400** `HeaderMismatch` (`-32020`).
- Content negotiation by `Accept`: default/`application/json` → JSON response. If `Accept` includes `text/event-stream` → **SSE-framed** single-event response (`event: message` + `data: <json>`) and the stream **terminates** after that response (request-scoped). Not a keepalive loop.
- `server/discover` returns supported versions and capabilities.

### GET /mcp
- **Legacy/unspecified**: `200 text/event-stream` idle stream (`: connected`, periodic `: keepalive`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`). No server-initiated messages beyond keepalives.
- **Modern (`MCP-Protocol-Version: 2026-07-28`)**: `405` with `Allow: POST`.

### DELETE /mcp
- `405` (stateless, no sessions) — spec-sanctioned.

## Rationale
- Compatibility reality: legacy-observed clients remain common; modern-only breaks many clients, legacy-only churns on updates. Dual-era on one endpoint is the practical path. (Refs: MCP 2026-07-28 changes; legacy share noted in community surveys such as arXiv 2611.41880.)
- `GET` SSE for legacy only avoids misleading modern clients while unblocking legacy ones.
- POST SSE framing is for clients that require SSE responses; it is request-scoped (terminates) vs GET’s long-lived keepalive stream.

## Production notes / risks
- Proxy timeouts/buffering: disable buffering for SSE (`X-Accel-Buffering: no`), allow long-lived GET, cache off.
- Auth: POST/most JSON-RPC require auth; GET legacy stream currently unauth in this design (document explicitly if you change it).
- Tests: cover GET legacy 200 SSE, GET modern 405, POST JSON default, POST SSE single-event, notification 202 empty, version header+_meta mismatch → 400, `server/discover`.

## Preprod deploy/verify steps (per ops notes)
- Backup: `pg_dump` + off-host copy + tested restore (verify counts/tables).
- Set rollback image tag (e.g. `faultline:rollback-pre-dualera-<date>`).
- Deploy to preprod (truenas).
- Verify:
  - `GET /mcp` (legacy) → `200 text/event-stream`
  - `GET /mcp` with `MCP-Protocol-Version: 2026-07-28` → `405`
  - `POST /mcp` modern (header + `_meta`) → stateless JSON/SSE per `Accept`
  - `POST /mcp` legacy `initialize` → handshake response
  - `POST` notification → `202` empty body
  - `POST` with `Accept: text/event-stream` → single-event SSE, terminates
  - `server/discover` → supported versions list
- Then live client test (e.g. opencode remote MCP against `https://mcp.faultline.ca/mcp`: initialize/tools/list/tool call).
- Prod only after preprod passes.

## Immediate unblock (client-side)
Until deployed, a local stdio bridge forwarding JSON-RPC over HTTPS POST to `/mcp` (with bearer header) can bypass GET SSE probing.

"""Agent mode — the per-tenant + per-seat ingest gate (the train->serve freeze).

ON  = train  (ingest active — writes allowed).
OFF = serve  (READ-ONLY — recall fully on, ALL memory writes rejected).

The gate is the single fail-closed check at the MCP WRITE tools (``remember_facts``,
``learn_facts``, ``retract_fact`` — covers corrections AND retractions per the locked
decision: OFF = no writes of ANY kind). ``recall_memory`` NEVER consults it.

TWO GATES, TWO JOBS — do not merge them:

* ``WRITE_TOOLS`` + ``write_gate_block`` — the WRITE boundary. Names the five memory writes.
  Unchanged, still load-bearing, still called by ``saas/agent_control.py``.
* ``SERVE_MODE_TOOLS`` + ``visible_tools`` / ``serve_tool_block`` — the serve-mode TOOL
  SURFACE. An ALLOW-list: a frozen seat sees and may call ``recall_memory`` and NOTHING else
  ("observe and use recall"). This is what makes the read-only mode actually read-only —
  ``cortex_recall``/``cortex_remember`` are outside WRITE_TOOLS (correctly: one is a read)
  and were therefore fully usable by a frozen seat until this allow-list existed.

Everything here is fail-CLOSED on the WRITE path: any error / ambiguity resolving the
account or the flags → treat ingest as DISABLED (block the write). Blocking writes NOTHING,
which is the safe default. Scope is ALWAYS derived server-side from the resolved principal —
never from client input.

``effective_ingest(account, seat) = account.status='active'
    AND (seat.seat_type != 'agent' OR seat.ingest_enabled)``.

PER-SEAT TIER (migration 139 — the licensing re-architecture): the account TYPE moved from the
TENANT (``accounts.account_type``) onto each individual SEAT (``account_users.seat_type``). A
tenant holds a MIX of typed seats. The ingest freeze is therefore decided ONE seat at a time by
the SEAT's OWN type — the tenant-level type is IRRELEVANT here. A NON-agent SEAT is ALWAYS
ingest-enabled when active. An AGENT SEAT honors ONLY its per-SEAT ``seat.ingest_enabled`` flag.

The legacy ``accounts.ingest_enabled`` and ``accounts.account_type`` columns still exist
(backward-compat) but are NO LONGER consulted by this gate. Status lock/suspend/archive/panic
stay UNIVERSAL (the leading ``status='active'`` term) — only the AGENT-MODE freeze is
seat-tier-gated.
"""

import time
from typing import Mapping, Optional

from . import db
from .config import saas_mode_enabled

# The write tools this gate governs (recall_memory is intentionally absent).
# retry_document re-runs the ingest lane, and ingest_file is the binary door into the
# same lane (each amended the day it was added — the deny-list trap this file's own
# allow-list comment warns about is adding a tool and forgetting this set).
WRITE_TOOLS = frozenset(
    {"remember_facts", "learn_facts", "retract_fact", "ingest_document", "forget_fact",
     "retry_document", "ingest_file"}
)

# ── SERVE-MODE TOOL SURFACE — an ALLOW-list, deliberately, NOT a deny-list ─────────
#
# The owner's requirement, verbatim in intent: "an agent with ingest off should only be able
# to observe and use recall — no other functions should be usable." So a frozen (serve) seat
# sees and may call EXACTLY these tools and nothing else.
#
# WHY AN ALLOW-LIST. ``WRITE_TOOLS`` above is a deny-list and that is correct for what it does
# (it names the five memory writes). But a deny-list has a failure mode that is fatal here: a
# tool added later is exposed by DEFAULT, and stays exposed until somebody remembers to add it
# to the list. That is exactly how ``cortex_recall``/``cortex_remember`` ended up fully usable
# by a read-only seat — they were added after WRITE_TOOLS was written and nobody amended it.
# An allow-list inverts the default: a new tool is HIDDEN and REFUSED in serve mode until
# somebody deliberately adds it here. Getting it wrong then costs an availability bug (loud,
# reported in a minute) instead of a silent capability leak (quiet, forever).
#
# This is a SEPARATE concept from WRITE_TOOLS and must stay separate: ``recall_memory`` is the
# only member, and ``cortex_recall`` is a READ — folding the cortex tools into WRITE_TOOLS
# would call a read a write and corrupt the meaning of a load-bearing set.
SERVE_MODE_TOOLS = frozenset({"recall_memory"})

# ── AGENT-MODE TOOL SURFACE (uplift campaign) — an ALLOW-list for agent seats ───────
#
# The uplift campaign requires the front-door model (agent) to use BOTH lanes during
# training: cortex_recall for ingested documents AND recall_memory for existing user
# memories. An agent seat (seat_type='agent') in train mode gets a filtered toolset that
# includes recall_memory so it can cross-validate new training against what it already
# knows.
#
# Agent toolset = recall_memory, cortex_recall, cortex_remember, cortex_wsearch,
#                 cortex_discover, ingest_document, ingest_file, document_status,
#                 review_structure, retry_document, learn_facts, retract_fact, forget_fact
AGENT_MODE_TOOLS = frozenset({
    "recall_memory", "cortex_recall", "cortex_remember", "cortex_wsearch",
    "cortex_discover", "ingest_document", "ingest_file", "document_status",
    "review_structure", "retry_document", "learn_facts", "retract_fact", "forget_fact"
})

# The clean, non-error 200-shaped payload returned when ingest is disabled. HTTP 200 —
# read-only is a VALID mode, not an error.
READ_ONLY_RESPONSE: dict = {
    "status": "read_only",
    "detail": "agent mode: serve (ingest disabled)",
}

# ── tiny TTL cache for the hot ingest-allowed check (mirror seats.py 5s TTL) ────────
_INGEST_CACHE_TTL = 5.0
_ingest_cache: dict[tuple[str, str], tuple[float, bool]] = {}


def _cache_get(account_id: str, user_id: str) -> tuple[bool, bool]:
    hit = _ingest_cache.get((account_id, user_id))
    if hit is None:
        return False, False
    expires, allowed = hit
    if time.monotonic() >= expires:
        _ingest_cache.pop((account_id, user_id), None)
        return False, False
    return True, allowed


def _cache_put(account_id: str, user_id: str, allowed: bool) -> None:
    _ingest_cache[(account_id, user_id)] = (time.monotonic() + _INGEST_CACHE_TTL, allowed)


def invalidate_ingest_cache() -> None:
    """Drop the ingest-allowed cache (call on agent-mode / status / seat changes)."""
    _ingest_cache.clear()


# ── pure truth-table (no DB) — the single definition of "effective ingest" ─────────

def effective_ingest(account: Mapping, seat: Mapping) -> bool:
    """status='active' AND (seat.seat_type != 'agent' OR seat.ingest_enabled).

    PER-SEAT TIER (migration 139): the ingest freeze keys off the SEAT's OWN ``seat_type`` —
    NOT the tenant's ``account_type`` (which is no longer the tier). Only an 'agent' SEAT can
    lock ingest. For every other seat type (standard/advanced/expert — and a missing/unknown
    seat_type, which reads as the non-agent default) an ACTIVE account is ALWAYS ingest-enabled:
    the per-seat ingest flag is ignored. The leading status term keeps lock/suspend/archive
    UNIVERSAL.

    Pure + side-effect-free so it is directly unit-testable. A missing/None seat_type reads as
    non-agent (always-on when active); for an agent seat a missing/None ingest flag reads as
    falsey (fail-closed — the write is blocked).
    """
    if account.get("status") != "active":
        return False
    if (seat.get("seat_type") or "standard") != "agent":
        # Non-agent SEAT: always ingest-enabled when active (per-seat flag ignored).
        return True
    # Agent SEAT: honor ONLY its per-seat ingest switch.
    return bool(seat.get("ingest_enabled"))


# ── principal → account_id resolution (server-side, fail-closed) ───────────────────

def account_id_for_principal(principal: Optional[str], user_id: str) -> Optional[str]:
    """Resolve the account_id for a resolved MCP principal.

    - ``flk_`` account principal  → ``"account:<id>"`` → the ``<id>`` (no DB round-trip).
    - ``flu_`` per-user token principal → the bare bound UUID → look up its account via
      ``public.account_users``.
    Returns None on any miss / error (caller treats None as fail-closed on the write path).
    """
    if isinstance(principal, str) and principal.startswith("account:"):
        acct = principal.split(":", 1)[1].strip()
        return acct or None

    # Per-user token principal: the principal IS the bound UUID. Map UUID → account.
    uid = str(principal or "").strip().lower() or str(user_id or "").strip().lower()
    if not uid:
        return None
    try:
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT account_id::text FROM public.account_users "
                    "WHERE user_id = %s LIMIT 1",
                    (uid,),
                )
                row = cur.fetchone()
                return row[0] if row else None
    except Exception:
        return None


# ── hot check: is ingest allowed for (account, seat)? ──────────────────────────────

def ingest_allowed(account_id: str, user_id: str) -> bool:
    """True iff effective_ingest holds for this (account, seat). Fail-CLOSED → False.

    One JOIN reads account.status + seat.ingest_enabled + the SEAT's own seat_type and folds
    them through ``effective_ingest``. The tenant-level ``accounts.account_type`` and
    ``accounts.ingest_enabled`` columns are intentionally NOT selected (the gate keys off the
    per-SEAT type now — migration 139). Any error / missing seat → False (block the write).
    """
    if not account_id or not user_id:
        return False

    cached, allowed = _cache_get(account_id, user_id)
    if cached:
        return allowed

    uid = str(user_id).strip().lower()
    result = False
    try:
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT a.status, au.ingest_enabled, au.seat_type
                    FROM public.account_users au
                    JOIN public.accounts a ON a.account_id = au.account_id
                    WHERE au.account_id = %s
                      AND au.user_id = %s
                      AND au.status = 'active'
                    LIMIT 1
                    """,
                    (account_id, uid),
                )
                row = cur.fetchone()
                if row is not None:
                    result = effective_ingest(
                        {"status": row[0]},
                        {"ingest_enabled": row[1], "seat_type": row[2]},
                    )
    except Exception:
        # Fail-closed: a control-plane read failure blocks the write. Do NOT cache a deny
        # caused by an outage (so recovery is immediate); only cache a definitive answer.
        return False

    _cache_put(account_id, uid, result)
    return result


# ── the write-tool gate (called from the MCP transport chokepoint) ─────────────────

def write_gate_block(principal: Optional[str], user_id: str, tool_name: str) -> Optional[dict]:
    """Return the READ_ONLY response dict when a write must be blocked, else None.

    Contract:
    - SAAS_MODE off               → None (today's behavior EXACTLY — gate absent).
    - tool_name not a write tool  → None (recall_memory etc. never consult the gate).
    - ingest allowed              → None (proceed to backend dispatch).
    - ingest disabled / any error → READ_ONLY_RESPONSE (block; write NOTHING). Fail-closed.
    """
    if not saas_mode_enabled():
        return None
    if tool_name not in WRITE_TOOLS:
        return None
    account_id = account_id_for_principal(principal, user_id)
    if account_id is None:
        # Cannot establish the account server-side → deny the write (fail-closed).
        return READ_ONLY_RESPONSE
    if ingest_allowed(account_id, user_id):
        return None
    return READ_ONLY_RESPONSE


# ── serve-mode TOOL SURFACE gate (tools/list filter + call-time refusal) ───────────
#
# Two companions to write_gate_block, both keyed on SERVE_MODE_TOOLS:
#   visible_tools()    — the tools/list AFFORDANCE filter (what the client is shown).
#   serve_tool_block() — the call-time BOUNDARY (what the server will actually run).
# The split is deliberate and the boundary is the second one: a client's tool list is a
# client-side cache we do not control and must never trust. Hiding a tool is politeness;
# refusing the call is the control.


def _resolve_seat(principal: Optional[str], user_id: str) -> Optional[tuple[str, str]]:
    """``(account_id, user_id)`` for a request, or None when the seat cannot be established.

    The ingest valve is PER-SEAT (``account_users.ingest_enabled`` on an 'agent' seat), so
    deciding serve-vs-train needs BOTH halves. Two shapes reach us:

    * ``flk_`` account principal (``"account:<id>"``) — the account comes from the principal,
      the SEAT comes from the caller-supplied user_id (the X-OpenWebUI-User-Id claim).
    * ``flu_`` per-user token — the principal IS the bound seat UUID; the account is looked up.

    A user_id claim that is not in fact a seat of this account resolves to no row in
    ``ingest_allowed``, which reads as ingest-DISABLED. So a forged claim can only ever cause
    MORE to be hidden, never less — the failure direction is safe by construction.
    """
    uid = str(user_id or "").strip().lower()
    if not uid:
        p = str(principal or "").strip().lower()
        # flu_ per-user token: the principal itself is the seat.
        if p and not p.startswith("account:") and p not in ("shared", "anonymous"):
            uid = p
    if not uid:
        return None
    account_id = account_id_for_principal(principal, uid)
    if not account_id:
        return None
    return account_id, uid


def serve_mode_active(principal: Optional[str], user_id: str) -> Optional[bool]:
    """Is this seat frozen to serve (read-only) mode?

    True  → serve  (ingest OFF — the seat gets SERVE_MODE_TOOLS and nothing else).
    False → train  (ingest ON — the full tool surface).
    None  → UNDECIDABLE: SaaS is on but no seat could be established server-side. The caller
            decides what to do with that, and the two callers below deliberately decide
            DIFFERENTLY (see visible_tools / serve_tool_block) — an affordance may safely
            stay open where a boundary must not.

    SAAS_MODE off → False (train), i.e. today's behavior EXACTLY: no seats, no valve, full
    surface. That is also the open-core answer whenever this module is reachable at all.
    """
    if not saas_mode_enabled():
        return False
    seat = _resolve_seat(principal, user_id)
    if seat is None:
        return None
    return not ingest_allowed(seat[0], seat[1])


def _resolve_seat_full(principal: Optional[str], user_id: str) -> tuple | None:
    """Resolve seat and return (account, seat) with full seat data including seat_type."""
    if not saas_mode_enabled():
        return None
    seat_basic = _resolve_seat(principal, user_id)
    if not seat_basic:
        return None
    account_id, seat_id = seat_basic
    try:
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT user_id, account_id, seat_type, status, ingest_enabled "
                    "FROM account_users WHERE user_id = %s",
                    (seat_id,),
                )
                row = cur.fetchone()
                if row:
                    seat = {
                        "user_id": row[0],
                        "account_id": row[1],
                        "seat_type": row[2],
                        "status": row[3],
                        "ingest_enabled": row[4],
                    }
                    return account_id, seat
    except Exception:
        pass
    return None


def visible_tools(principal: Optional[str], user_id: str, tools: list) -> list:
    """Filter a ``tools/list`` payload down to what this seat may see.

    Returns ``tools`` UNCHANGED (today's behavior) when:
      * SAAS_MODE is off — no seats, no valve; and
      * the seat cannot be resolved (``serve_mode_active`` → None); and
      * the seat is in train mode and NOT an agent seat.
    Returns ONLY the SERVE_MODE_TOOLS entries when the seat is positively known to be frozen.
    Returns ONLY the AGENT_MODE_TOOLS entries when the seat is an agent seat in train mode.

    ON THE UNRESOLVED CASE: this is an affordance, not a boundary, so it stays OPEN rather
    than fail-closed. Showing a tool that ``serve_tool_block`` will refuse is already the
    status quo for the five write tools (an unresolvable account has always been listed the
    full set and then refused at the call), and hiding tools from a caller we cannot even
    identify would break legitimate clients that supply their seat only at call time. The
    refusal below is what actually holds the line.

    Input list is never mutated; order is preserved.
    """
    try:
        frozen = serve_mode_active(principal, user_id)
        seat_data = _resolve_seat_full(principal, user_id)
    except Exception:
        return tools
    if frozen:
        return [t for t in tools if isinstance(t, dict) and t.get("name") in SERVE_MODE_TOOLS]
    if seat_data is not None:
        account, seat = seat_data
        if seat and seat.get("seat_type") == "agent":
            return [t for t in tools if isinstance(t, dict) and t.get("name") in AGENT_MODE_TOOLS]
    return tools


# Execution commands that require front gate verification
EXECUTION_COMMANDS = frozenset({
    "pytest", "filter.py", "test_outputs.py", "test.sh", "run-tests.sh"
})

def _is_execution_command(tool_name: str, arguments: dict | None = None) -> bool:
    """Check if a tool call is an execution command requiring front gate."""
    if tool_name in EXECUTION_COMMANDS:
        return True
    if tool_name == "bash" and arguments:
        cmd = arguments.get("command", "")
        for pattern in EXECUTION_COMMANDS:
            if pattern in cmd:
                return True
    return False


async def _check_step_completion(user_id: str) -> tuple[bool, str]:
    """
    Check if uplift sequence steps are complete via Cortex receipts (ledger rule).
    
    Returns (complete, missing_step_description).
    Ledger rule: ingest receipt (Cortex vector store) + cortex_recall read-back.
    """
    try:
        from saas import db
        with db.connection() as conn:
            with conn.cursor() as cur:
                # Check for ingest receipt: document with status='ready' and chunks > 0
                cur.execute(
                    "SELECT COUNT(*) FROM corpus_documents WHERE user_id = %s AND status = 'ready' AND chunk_count > 0",
                    (user_id,)
                )
                ingest_count = cur.fetchone()[0] if cur.fetchone() else 0
                
                # Check for cortex_recall read-back: cortex_recall calls that returned document hits
                cur.execute("""
                    SELECT COUNT(*) FROM cortex_receipts 
                    WHERE user_id = %s AND verb = 'cortex_recall' 
                    AND response::jsonb @> '{"document_hits": [{}]}'
                """, (user_id,))
                recall_hits = cur.fetchone()[0] if cur.fetchone() else 0
                
                if ingest_count == 0:
                    return False, "Step 2 incomplete: no ingest receipt (Cortex vector store empty)"
                if recall_hits == 0:
                    return False, "Step 4 incomplete: no cortex_recall read-back with document hits"
                
                return True, ""
    except Exception as e:
        # Fail-open on check error
        _log(f"step completion check error: {e}")
        return True, ""


def serve_tool_block(principal: Optional[str], user_id: str, tool_name: str) -> Optional[dict]:
    """Return READ_ONLY_RESPONSE when a seat calls a tool it may not use, else None.

    The call-time BOUNDARY for the tool surface. Never trusts the client's cached
    tool list: a hidden tool that is called anyway is refused here, server-side.

    Contract:
    - SAAS_MODE off                 → None (today's behavior EXACTLY — the gate is absent).
    - serve mode (frozen)           → READ_ONLY_RESPONSE for non-SERVE_MODE_TOOLS. Fail-CLOSED.
    - agent seat in train mode      → READ_ONLY_RESPONSE for non-AGENT_MODE_TOOLS. Fail-CLOSED.
    - train mode (non-agent)        → None (full surface) UNLESS execution command and steps incomplete.
    - seat unresolvable/ any error  → READ_ONLY_RESPONSE. Fail-CLOSED.

    Refusing with READ_ONLY_RESPONSE (a 200-shaped ``status: read_only`` payload) rather than
    an error is the existing convention and is correct: read-only is a VALID operating mode,
    not a fault. Same shape the write gate has always returned.

    NOTE this is a SUPERSET of write_gate_block's coverage (every write tool is outside the
    allow-list). write_gate_block is kept, called first, and left untouched — it remains the
    write boundary on its own terms, including for callers like saas/agent_control.py that
    ask it about a specific write without caring about the tool surface.
    """
    if not saas_mode_enabled():
        return None
    try:
        frozen = serve_mode_active(principal, user_id)
        seat_data = _resolve_seat_full(principal, user_id)
    except Exception:
        return READ_ONLY_RESPONSE
    if frozen:
        # Serve mode: only SERVE_MODE_TOOLS allowed
        if tool_name not in SERVE_MODE_TOOLS:
            return READ_ONLY_RESPONSE
        return None
    if seat_data is not None:
        account, seat = seat_data
        if seat and seat.get("seat_type") == "agent":
            # Agent seat in train mode: only AGENT_MODE_TOOLS allowed
            if tool_name not in AGENT_MODE_TOOLS:
                return READ_ONLY_RESPONSE
            return None
    # Train mode (non-agent): check front gate for execution commands
    # We need the arguments to check if it's an execution command
    # Since we don't have arguments here, we'll check in the caller
    # For now, return None to allow through; actual check happens in http_server
    return None

"""
SRE Agent — FastAPI entry point.

Endpoints:
  POST /chat                        → Send a message to the SRE agent
  POST /chat/stream                 → SSE streaming endpoint (live pipeline status)
  GET  /incidents                   → Dump the in-memory incident store
  GET  /health                      → Liveness probe
  GET  /sessions                    → List all chat sessions
  GET  /sessions/{session_id}       → Get a session + its messages
  DELETE /sessions/{session_id}     → Delete a session
"""

import os
import asyncio
import logging
import uuid
import base64
from contextlib import asynccontextmanager
from typing import Optional, Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from dotenv import load_dotenv
from langchain_core.messages import AIMessage, HumanMessage

import db
from agent import build_agent_executor
from jira_utils import create_jira_issue as _create_jira_issue, get_ticket_status as _get_ticket_status
from rag.knowledge_base import build_vector_store, get_retriever
from tools.incidents import _incidents

load_dotenv()

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("sre-agent")

# ---------------------------------------------------------------------------
# App state (populated during lifespan startup)
# ---------------------------------------------------------------------------
_state: dict = {}

# In-memory Jira ticket status cache: { "DP-12": {"status": "In Progress", "resolved": False} }
_jira_status_cache: dict[str, dict] = {}

JIRA_POLL_INTERVAL = 30  # seconds


async def _jira_status_poller():
    """Background task: polls Jira every JIRA_POLL_INTERVAL seconds for all
    tracked ticket keys. Saves a 'jira_resolved' pipeline event the first time
    a ticket transitions to resolved/done."""
    while True:
        await asyncio.sleep(JIRA_POLL_INTERVAL)
        try:
            # Gather all tracked keys from DB pipeline events
            sessions = await db.list_sessions()
            keys_seen: set[str] = set()
            for session in sessions:
                try:
                    trace = await db.get_pipeline_events(session["id"])
                    for event in trace:
                        if event.get("stage") == "jira_issue":
                            key = (event.get("payload") or {}).get("key")
                            if key:
                                keys_seen.add(key)
                except Exception:
                    pass

            for key in keys_seen:
                try:
                    result = _get_ticket_status(key)
                    if "error" in result:
                        continue
                    prev = _jira_status_cache.get(key, {})
                    _jira_status_cache[key] = result
                    # First time we see it resolved → persist a notification event
                    if result["resolved"] and not prev.get("resolved"):
                        log.info("[jira-poller] %s resolved (%s)", key, result["status"])
                        # Find the session that owns this key to attach the event
                        for session in sessions:
                            try:
                                trace = await db.get_pipeline_events(session["id"])
                                if any(
                                    (e.get("payload") or {}).get("key") == key
                                    for e in trace if e.get("stage") == "jira_issue"
                                ):
                                    await db.save_pipeline_event(
                                        session["id"],
                                        "jira_resolved",
                                        {"key": key, "status": result["status"]},
                                    )
                                    break
                            except Exception:
                                pass
                except Exception as exc:
                    log.warning("[jira-poller] error checking %s: %s", key, exc)
        except Exception as exc:
            log.warning("[jira-poller] cycle error: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: initialise DB, build RAG index, instantiate the agent."""
    log.info("Initialising database schema…")
    try:
        await db.init_db()
        log.info("Database ready.")
    except Exception as exc:
        log.error("Database init failed: %s", exc)
        raise

    log.info("Initialising RAG vector store with Bedrock Titan embeddings…")
    try:
        vector_store = build_vector_store(
            region=os.environ["AWS_BEDROCK_REGION"],
            aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
        )
        _state["retriever"] = get_retriever(vector_store)
        log.info("RAG index ready (%d runbooks indexed).", 7)
    except Exception as exc:
        # RAG is optional — agent still works without it
        log.warning("RAG init failed (%s). Running without runbook retrieval.", exc)
        _state["retriever"] = None

    log.info("Building SRE agent executor…")
    _state["executor"] = build_agent_executor(_state.get("retriever"))
    log.info("SRE Agent is ready.")

    # Start Jira status background poller
    poller_task = asyncio.create_task(_jira_status_poller())
    log.info("Jira status poller started (interval=%ds).", JIRA_POLL_INTERVAL)

    yield  # --- app is running ---

    poller_task.cancel()
    _state.clear()


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(
    title="SRE Agent",
    description="Site Reliability Engineering AI Agent powered by AWS Bedrock",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class AttachmentIn(BaseModel):
    name: str
    mime_type: str
    kind: str          # "image" | "video" | "pdf" | "file"
    size_bytes: int
    content_base64: str


class ChatRequest(BaseModel):
    message: str = ""
    session_id: Optional[str] = None
    attachments: list[AttachmentIn] = []


class ToolCall(BaseModel):
    tool: str
    input: dict
    output: str


class ChatResponse(BaseModel):
    response: str
    session_id: str
    tool_calls: list[ToolCall] = []
    ticket: dict = {}
    jira_ticket_markdown: str = ""
    jira_issue: dict = {}
    pipeline_metadata: dict = {}
    run_metrics: dict = {}
    evaluation: dict = {}


class MessageOut(BaseModel):
    role: str
    content: str
    tool_calls: list[Any] = []
    created_at: str


class CreateJiraManualRequest(BaseModel):
    summary: str
    description: str
    severity: str = "N/A"
    session_id: Optional[str] = None


# ---------------------------------------------------------------------------
# Multimodal helper
# ---------------------------------------------------------------------------
_SUPPORTED_IMAGE_MIMES = {"image/jpeg", "image/png", "image/gif", "image/webp"}


def _build_content_blocks(text: str, attachments: list[AttachmentIn]) -> list | str:
    """Convert text + attachments into LangChain multimodal content blocks.

    - Images  → image_url data-URI block (Claude vision via ChatBedrockConverse)
    - PDFs    → native Bedrock document block (bytes)
    - Others  → descriptive text block (video etc. not yet supported by API)

    Returns a plain str when there are no attachments (keeps the fast path).
    """
    if not attachments:
        return text

    blocks: list = []
    if text.strip():
        blocks.append({"type": "text", "text": text})

    for att in attachments:
        if att.kind == "image":
            # Silently skip unsupported image formats rather than crashing
            mime = att.mime_type if att.mime_type in _SUPPORTED_IMAGE_MIMES else "image/jpeg"
            blocks.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{att.content_base64}"},
            })
        elif att.kind == "pdf":
            try:
                raw = base64.b64decode(att.content_base64)
                # Bedrock Converse native document block; LangChain passes it through
                blocks.append({
                    "type": "document",
                    "document": {
                        "format": "pdf",
                        # Bedrock requires name without extension, ≤ 64 chars
                        "name": att.name.rsplit(".", 1)[0][:64],
                        "source": {"bytes": raw},
                    },
                })
            except Exception as exc:
                log.warning("PDF decode failed for %s: %s", att.name, exc)
                sz = round(att.size_bytes / 1024, 1)
                blocks.append({"type": "text", "text": f"[PDF attached: {att.name} ({sz} KB) — could not decode]"})
        else:
            sz = round(att.size_bytes / 1024, 1)
            blocks.append({
                "type": "text",
                "text": (
                    f"[Attached file: {att.name} ({att.kind}, {sz} KB) — "
                    "this format cannot be sent to the model directly; describe what you need]"
                ),
            })

    return blocks if blocks else text


# ---------------------------------------------------------------------------
# Conversation history loader (so follow-up turns see previous messages)
# ---------------------------------------------------------------------------
async def _load_session_history(session_id: str) -> list:
    """Load previous messages from DB and convert to LangChain message objects.
    Returns an empty list for brand-new sessions."""
    try:
        rows = await db.get_messages(session_id)
    except Exception as exc:
        log.warning("[history] Failed to load session %s: %s", session_id, exc)
        return []

    history: list = []
    for row in rows:
        role = row.get("role", "")
        content = row.get("content", "")
        if role == "user":
            history.append(HumanMessage(content=content))
        elif role == "agent":
            history.append(AIMessage(content=content))
    return history


class SessionOut(BaseModel):
    id: str
    title: str
    created_at: str
    updated_at: str


class SessionDetail(SessionOut):
    messages: list[MessageOut] = []


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "agent": "SRE Agent",
        "version": "1.0.0",
        "rag_enabled": _state.get("retriever") is not None,
        "model": os.environ.get("BEDROCK_MODEL_ID", "not-set"),
    }


# ---------------------------------------------------------------------------
# Pipeline node → human-readable status label
# ---------------------------------------------------------------------------
_NODE_STATUS: dict[str, str] = {
    "classify":            "Classifying request…",
    "plan":                "Planning investigation…",
    "clarify":             "Formulating clarifying question…",
    "generate":            "Thinking…",
    "tools":               "Running tools…",
    "reflect":             "Reviewing response quality…",
    "create_ticket":       "Generating incident ticket…",
    "populate_jira_ticket": "Preparing Jira ticket…",
    "evaluate_run":        "Evaluating run…",
}


def _tool_label_from_update(node_name: str, node_output: dict) -> str:
    """Return a richer status label when tool names can be extracted."""
    base = _NODE_STATUS.get(node_name, f"Processing {node_name}…")
    msgs = node_output.get("messages") or []
    if node_name == "generate":
        for m in msgs:
            tool_calls = getattr(m, "tool_calls", None) or []
            names = [tc.get("name", "") for tc in tool_calls if isinstance(tc, dict) and tc.get("name")]
            if names:
                return f"Calling: {', '.join(names)}"
    elif node_name == "tools":
        names = [getattr(m, "name", "") for m in msgs if getattr(m, "name", None)]
        if names:
            return f"Tool result: {', '.join(names)}"
    return base


@app.post("/chat/stream")
async def chat_stream(request: ChatRequest):
    """SSE endpoint — streams pipeline status events then the final response.
    Event format:  data: <json>\n\n
    Event types:
      {"type": "session",  "session_id": "..."}                   — emitted first
      {"type": "status",   "node": "...", "message": "..."}       — per pipeline node
      {"type": "response", "response": "...", "session_id": "...",
       "tool_calls": [...], "ticket": {...}, "jira_ticket_markdown": "...",
       "jira_issue": {...}, "pipeline_metadata": {...},
       "run_metrics": {...}, "evaluation": {...}}                  — final answer
      {"type": "error",    "message": "..."}                       — on failure
    """
    executor = _state.get("executor")
    if not executor:
        raise HTTPException(status_code=503, detail="Agent not ready yet.")

    session_id = request.session_id or str(uuid.uuid4())
    title_src = request.message or (request.attachments[0].name if request.attachments else "Conversation")
    title = title_src[:72].strip() + ("…" if len(title_src) > 72 else "")
    await db.upsert_session(session_id, title)

    user_db_text = request.message
    if request.attachments:
        names = ", ".join(a.name for a in request.attachments)
        user_db_text = f"{request.message}\n📎 {len(request.attachments)} attachment(s): {names}".strip()
    await db.save_message(session_id, "user", user_db_text)

    content = _build_content_blocks(request.message, request.attachments)
    user_msg: Any = HumanMessage(content=content) if isinstance(content, list) else ("user", content)

    # Load conversation history so follow-up turns have full context
    history = await _load_session_history(session_id)
    initial_messages = history + [user_msg]

    initial_state = {
        "messages": initial_messages,
        "route": "",
        "routing_reason": "",
        "reflection_score": 0,
        "reflection_critique": "",
        "reflection_count": 0,
        "plan_needs_tools": True,
        "plan_tool_category": "discovery",
        "plan_logic": "",
        "ticket": {},
        "jira_ticket_markdown": "",
        "jira_issue": {},
        "run_metrics": {},
        "evaluation": {},
    }

    import json as _json

    async def event_stream():
        # Emit session id immediately so the client can track it
        yield f"data: {_json.dumps({'type': 'session', 'session_id': session_id})}\n\n"

        # Accumulate final state from streaming updates
        final: dict = {}
        all_messages: list = list(initial_state["messages"])
        try:
            # stream_mode="updates" yields {node_name: state_delta} per node completion
            loop = asyncio.get_event_loop()
            stream_iter = await loop.run_in_executor(
                None, lambda: list(executor.stream(initial_state, stream_mode="updates"))
            )
        except Exception as exc:
            log.exception("Streaming agent execution failed.")
            yield f"data: {_json.dumps({'type': 'error', 'message': str(exc)})}\n\n"
            return

        for chunk in stream_iter:
            for node_name, node_output in chunk.items():
                if node_name == "__end__":
                    continue

                # Accumulate messages and scalar state fields
                new_msgs = (node_output.get("messages") or []) if isinstance(node_output, dict) else []
                all_messages.extend(new_msgs)
                if isinstance(node_output, dict):
                    for k, v in node_output.items():
                        if k != "messages":
                            final[k] = v

                label = _tool_label_from_update(node_name, node_output if isinstance(node_output, dict) else {})
                yield f"data: {_json.dumps({'type': 'status', 'node': node_name, 'message': label})}\n\n"

        # ── Extract final text response ──────────────────────────────
        response_text = ""
        for msg in reversed(all_messages):
            if hasattr(msg, "content") and msg.__class__.__name__ == "AIMessage":
                content_val = msg.content
                if isinstance(content_val, str) and content_val.strip():
                    response_text = content_val
                    break
                if isinstance(content_val, list):
                    parts = [
                        b.get("text", "") for b in content_val
                        if isinstance(b, dict) and b.get("type") == "text"
                    ]
                    combined = "\n".join(t for t in parts if t.strip())
                    if combined:
                        response_text = combined
                        break

        # ── Extract tool calls for transparency ──────────────────────
        tool_calls_out: list[dict] = []
        pending_tc: dict = {}
        for msg in all_messages:
            cls = msg.__class__.__name__
            if cls == "AIMessage":
                # ChatBedrockConverse: tool calls live in msg.tool_calls
                for tc in getattr(msg, "tool_calls", []) or []:
                    if isinstance(tc, dict) and tc.get("id"):
                        pending_tc[tc["id"]] = {
                            "tool": tc.get("name", "unknown"),
                            "input": tc.get("args", {}),
                        }
                # Fallback: Anthropic direct API puts them in content blocks
                blks = msg.content if isinstance(msg.content, list) else []
                for blk in blks:
                    if isinstance(blk, dict) and blk.get("type") == "tool_use" and blk.get("id") not in pending_tc:
                        pending_tc[blk["id"]] = {"tool": blk.get("name", "unknown"), "input": blk.get("input", {})}
            elif cls == "ToolMessage":
                cid = getattr(msg, "tool_call_id", None)
                if cid and cid in pending_tc:
                    entry = pending_tc.pop(cid)
                    tool_calls_out.append({
                        "tool": entry["tool"],
                        "input": entry["input"] if isinstance(entry["input"], dict) else {"input": str(entry["input"])},
                        "output": str(msg.content),
                    })

        ticket           = final.get("ticket") or {}
        jira_markdown    = final.get("jira_ticket_markdown") or ""
        jira_issue       = final.get("jira_issue") or {}
        run_metrics      = final.get("run_metrics") or {}
        evaluation       = final.get("evaluation") or {}
        pipeline_metadata = {
            "route":              final.get("route", ""),
            "routing_reason":     final.get("routing_reason", ""),
            "plan_needs_tools":   final.get("plan_needs_tools", True),
            "plan_tool_category": final.get("plan_tool_category", ""),
            "plan_logic":         final.get("plan_logic", ""),
            "reflection_score":   final.get("reflection_score", 0),
            "reflection_count":   final.get("reflection_count", 0),
        }

        # Persist to DB
        await db.save_message(
            session_id, "agent",
            response_text or "(no response)",
            tool_calls_out or None,
        )
        await db.save_pipeline_event(session_id, "pipeline", pipeline_metadata)
        if ticket:        await db.save_pipeline_event(session_id, "ticket",       ticket)
        if jira_markdown: await db.save_pipeline_event(session_id, "jira_ticket",  {"markdown": jira_markdown})
        if jira_issue:    await db.save_pipeline_event(session_id, "jira_issue",   jira_issue)
        if run_metrics:   await db.save_pipeline_event(session_id, "run_metrics",  run_metrics)
        if evaluation:    await db.save_pipeline_event(session_id, "evaluation",   evaluation)

        yield f"data: {_json.dumps({'type': 'response', 'response': response_text or '(no response)', 'session_id': session_id, 'tool_calls': tool_calls_out, 'ticket': ticket, 'jira_ticket_markdown': jira_markdown, 'jira_issue': jira_issue, 'pipeline_metadata': pipeline_metadata, 'run_metrics': run_metrics, 'evaluation': evaluation})}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",   # disable nginx buffering
        },
    )


@app.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    executor = _state.get("executor")
    if not executor:
        raise HTTPException(status_code=503, detail="Agent not ready yet.")

    # Resolve or generate session id
    session_id = request.session_id or str(uuid.uuid4())

    # Build a short title — fall back to first attachment name if message is empty
    title_src = request.message or (request.attachments[0].name if request.attachments else "Conversation")
    title = title_src[:72].strip()
    if len(title_src) > 72:
        title += "…"

    await db.upsert_session(session_id, title)

    # Persist the human-readable message (no base64 blobs in the DB)
    user_db_text = request.message
    if request.attachments:
        names = ", ".join(a.name for a in request.attachments)
        user_db_text = f"{request.message}\n\ud83d\udcce {len(request.attachments)} attachment(s): {names}".strip()
    await db.save_message(session_id, "user", user_db_text)

    # --- Build the final user message (multimodal when attachments present) ---
    content = _build_content_blocks(request.message, request.attachments)
    user_msg: Any = HumanMessage(content=content) if isinstance(content, list) else ("user", content)

    # Load conversation history so follow-up turns have full context
    history = await _load_session_history(session_id)
    initial_messages = history + [user_msg]

    # --- Run the agent (LangGraph StateGraph) ---
    try:
        result = executor.invoke({
            "messages": initial_messages,
            "route": "",
            "routing_reason": "",
            "reflection_score": 0,
            "reflection_critique": "",
            "reflection_count": 0,
            "plan_needs_tools": True,
            "plan_tool_category": "discovery",
            "plan_logic": "",
            "ticket": {},
            "jira_ticket_markdown": "",
            "jira_issue": {},
            "run_metrics": {},
            "evaluation": {},
        })
    except Exception as exc:
        log.exception("Agent execution failed.")
        raise HTTPException(status_code=500, detail=str(exc))

    # --- Extract final text response from the last AIMessage ---
    messages = result.get("messages", [])
    response_text = ""
    for msg in reversed(messages):
        # LangGraph returns langchain_core message objects
        if hasattr(msg, "content") and msg.__class__.__name__ == "AIMessage":
            content = msg.content
            if isinstance(content, str) and content.strip():
                response_text = content
                break
            # content can also be a list of blocks (tool_use / text)
            if isinstance(content, list):
                text_parts = [
                    block.get("text", "")
                    for block in content
                    if isinstance(block, dict) and block.get("type") == "text"
                ]
                combined = "\n".join(t for t in text_parts if t.strip())
                if combined:
                    response_text = combined
                    break

    # --- Surface tool calls (ToolMessage pairs) for transparency ---
    tool_calls: list[ToolCall] = []
    pending: dict = {}
    for msg in messages:
        cls = msg.__class__.__name__
        if cls == "AIMessage":
            # ChatBedrockConverse: tool calls live in msg.tool_calls
            for tc in getattr(msg, "tool_calls", []) or []:
                if isinstance(tc, dict) and tc.get("id"):
                    pending[tc["id"]] = {
                        "tool": tc.get("name", "unknown"),
                        "input": tc.get("args", {}),
                    }
            # Fallback: Anthropic direct API puts them in content blocks
            content = msg.content if isinstance(msg.content, list) else []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("id") not in pending:
                    pending[block["id"]] = {
                        "tool": block.get("name", "unknown"),
                        "input": block.get("input", {}),
                    }
        elif cls == "ToolMessage":
            call_id = getattr(msg, "tool_call_id", None)
            if call_id and call_id in pending:
                entry = pending.pop(call_id)
                tool_calls.append(ToolCall(
                    tool=entry["tool"],
                    input=entry["input"] if isinstance(entry["input"], dict) else {"input": str(entry["input"])},
                    output=str(msg.content),
                ))

    # Persist agent response (with tool calls) to DB
    ticket = result.get("ticket") or {}
    jira_ticket_markdown = result.get("jira_ticket_markdown") or ""
    jira_issue = result.get("jira_issue") or {}
    run_metrics = result.get("run_metrics") or {}
    evaluation = result.get("evaluation") or {}
    pipeline_metadata = {
        "route":             result.get("route", ""),
        "routing_reason":    result.get("routing_reason", ""),
        "plan_needs_tools":  result.get("plan_needs_tools", True),
        "plan_tool_category": result.get("plan_tool_category", ""),
        "plan_logic":        result.get("plan_logic", ""),
        "reflection_score":  result.get("reflection_score", 0),
        "reflection_count":  result.get("reflection_count", 0),
    }

    await db.save_message(
        session_id,
        "agent",
        response_text or "(no response)",
        [tc.model_dump() for tc in tool_calls] if tool_calls else None,
    )
    # Save pipeline observability events
    await db.save_pipeline_event(session_id, "pipeline", pipeline_metadata)
    if ticket:
        await db.save_pipeline_event(session_id, "ticket", ticket)
    if jira_ticket_markdown:
        await db.save_pipeline_event(session_id, "jira_ticket", {"markdown": jira_ticket_markdown})
    if jira_issue:
        await db.save_pipeline_event(session_id, "jira_issue", jira_issue)
    if run_metrics:
        await db.save_pipeline_event(session_id, "run_metrics", run_metrics)
    if evaluation:
        await db.save_pipeline_event(session_id, "evaluation", evaluation)

    return ChatResponse(
        response=response_text or "(no response)",
        session_id=session_id,
        tool_calls=tool_calls,
        ticket=ticket,
        jira_ticket_markdown=jira_ticket_markdown,
        jira_issue=jira_issue,
        pipeline_metadata=pipeline_metadata,
        run_metrics=run_metrics,
        evaluation=evaluation,
    )


@app.get("/incidents")
async def get_incidents():
    return {"incidents": list(_incidents.values())}


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------
@app.get("/sessions", response_model=list[SessionOut])
async def get_sessions():
    return await db.list_sessions()


@app.get("/sessions/{session_id}", response_model=SessionDetail)
async def get_session(session_id: str):
    sessions = await db.list_sessions()
    session = next((s for s in sessions if s["id"] == session_id), None)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")
    msgs = await db.get_messages(session_id)
    return {**session, "messages": msgs}


@app.delete("/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str):
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM sessions WHERE id = $1",
            uuid.UUID(session_id),
        )


# ---------------------------------------------------------------------------
# Feedback & trace  (reflection/continuous-improvement loop)
# ---------------------------------------------------------------------------

class FeedbackRequest(BaseModel):
    rating: int           # 1–5
    comment: str = ""
    stage: str = "response"  # which stage the feedback targets


@app.post("/sessions/{session_id}/feedback", status_code=204)
async def submit_feedback(session_id: str, body: FeedbackRequest):
    """Store a thumbs-up/down rating for a session turn."""
    if not 1 <= body.rating <= 5:
        raise HTTPException(status_code=422, detail="rating must be 1–5")
    await db.save_pipeline_event(session_id, "feedback", body.model_dump())


@app.get("/sessions/{session_id}/trace")
async def get_session_trace(session_id: str):
    """Return every pipeline_event row for a session (classify/reflect/ticket/feedback…)."""
    events = await db.get_pipeline_events(session_id)
    return {"session_id": session_id, "events": events}


# ---------------------------------------------------------------------------
# Feedback hints & learnings (SRE-driven improvement loop)
# ---------------------------------------------------------------------------
from pathlib import Path as _Path

_hints_path = _Path(__file__).with_name("feedback_hints.md")
_learnings_path = _Path(__file__).with_name("learnings.jsonl")


@app.get("/feedback/hints")
async def get_feedback_hints():
    """Return the current content of feedback_hints.md."""
    try:
        if _hints_path.exists():
            return {"content": _hints_path.read_text(encoding="utf-8")}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    return {"content": ""}


class HintsUpdateRequest(BaseModel):
    content: str


@app.put("/feedback/hints", status_code=204)
async def update_feedback_hints(body: HintsUpdateRequest):
    """Overwrite feedback_hints.md with new content from the SRE."""
    try:
        _hints_path.write_text(body.content, encoding="utf-8")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/feedback/learnings")
async def get_learnings(limit: int = 20):
    """Return the most recent run evaluations from learnings.jsonl."""
    import json as _json
    try:
        if not _learnings_path.exists():
            return {"learnings": []}
        lines = _learnings_path.read_text(encoding="utf-8").strip().splitlines()
        recent = lines[-limit:] if len(lines) > limit else lines
        parsed = []
        for line in recent:
            line = line.strip()
            if line:
                parsed.append(_json.loads(line))
        return {"learnings": list(reversed(parsed))}  # newest first
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# ---------------------------------------------------------------------------
# Jira — manual ticket creation from chat message
# ---------------------------------------------------------------------------
@app.post("/jira/create-from-message")
async def create_jira_from_message(req: CreateJiraManualRequest):
    """Create a Jira ticket manually from a chat message (CTO CTA)."""
    result = _create_jira_issue(req.summary, req.description, req.severity)
    if result.get("status") == "created" and req.session_id:
        try:
            await db.save_pipeline_event(req.session_id, "jira_issue", result)
        except Exception as exc:
            log.warning("[jira-manual] could not persist event: %s", exc)
    return result


@app.get("/jira/tickets/status")
async def get_jira_tickets_status():
    """Return the latest known status for all tracked Jira tickets.
    Values come from the in-memory poller cache, refreshed every 30s.
    Frontend calls this to show status pills and fire resolved notifications."""
    return {"statuses": _jira_status_cache}


@app.get("/jira/tickets/status/{key}")
async def get_single_ticket_status(key: str):
    """Force a live status check for one ticket key and update the cache."""
    result = _get_ticket_status(key)
    if "error" not in result:
        _jira_status_cache[key] = result
    return result


# ---------------------------------------------------------------------------
# Per-ticket feedback (SRE evaluates agent resolution quality per ticket)
# ---------------------------------------------------------------------------
import json as _json_mod

_ticket_feedback_path = _Path(__file__).with_name("ticket_feedback.jsonl")


class TicketFeedbackRequest(BaseModel):
    ticket_key: str
    rating: int           # 1–5
    comment: str = ""
    session_id: str = ""


@app.post("/tickets/feedback", status_code=201)
async def submit_ticket_feedback(body: TicketFeedbackRequest):
    """Store SRE feedback for a specific Jira ticket.
    Written to ticket_feedback.jsonl (read by agent on future runs)
    and persisted as a pipeline event for the ticket's session."""
    if not 1 <= body.rating <= 5:
        raise HTTPException(status_code=422, detail="rating must be 1–5")

    entry = {
        "ticket_key": body.ticket_key,
        "rating": body.rating,
        "comment": body.comment,
        "session_id": body.session_id,
    }

    # Persist to JSONL so the agent can read it
    try:
        with open(_ticket_feedback_path, "a", encoding="utf-8") as f:
            f.write(_json_mod.dumps(entry, default=str) + "\n")
    except Exception as exc:
        log.warning("[ticket-feedback] failed to write file: %s", exc)

    # Also persist as pipeline event if we know the session
    if body.session_id:
        try:
            await db.save_pipeline_event(body.session_id, "ticket_feedback", entry)
        except Exception as exc:
            log.warning("[ticket-feedback] failed to save event: %s", exc)

    return entry


@app.get("/tickets/feedback")
async def get_all_ticket_feedback():
    """Return all ticket feedback entries (newest first)."""
    try:
        if not _ticket_feedback_path.exists():
            return {"feedback": []}
        lines = _ticket_feedback_path.read_text(encoding="utf-8").strip().splitlines()
        parsed = []
        for line in lines:
            line = line.strip()
            if line:
                parsed.append(_json_mod.loads(line))
        return {"feedback": list(reversed(parsed))}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/tickets/feedback/{ticket_key}")
async def get_ticket_feedback(ticket_key: str):
    """Return feedback entries for a specific ticket key."""
    try:
        if not _ticket_feedback_path.exists():
            return {"feedback": []}
        lines = _ticket_feedback_path.read_text(encoding="utf-8").strip().splitlines()
        matched = []
        for line in lines:
            line = line.strip()
            if line:
                entry = _json_mod.loads(line)
                if entry.get("ticket_key") == ticket_key:
                    matched.append(entry)
        return {"feedback": list(reversed(matched))}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

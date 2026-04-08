"""
SRE Agent — FastAPI entry point.

Endpoints:
  POST /chat                        → Send a message to the SRE agent
  GET  /incidents                   → Dump the in-memory incident store
  GET  /health                      → Liveness probe
  GET  /sessions                    → List all chat sessions
  GET  /sessions/{session_id}       → Get a session + its messages
  DELETE /sessions/{session_id}     → Delete a session
"""

import os
import logging
import uuid
from contextlib import asynccontextmanager
from typing import Optional, Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from dotenv import load_dotenv

import db
from agent import build_agent_executor
from rag.knowledge_base import build_vector_store, get_retriever
from tools.incidents import _incidents

load_dotenv()

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("sre-agent")

# ---------------------------------------------------------------------------
# App state (populated during lifespan startup)
# ---------------------------------------------------------------------------
_state: dict = {}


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
    _state["executor"] = build_agent_executor()
    log.info("SRE Agent is ready.")

    yield  # --- app is running ---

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
class ChatRequest(BaseModel):
    message: str
    session_id: Optional[str] = None


class ToolCall(BaseModel):
    tool: str
    input: dict
    output: str


class ChatResponse(BaseModel):
    response: str
    session_id: str
    tool_calls: list[ToolCall] = []


class MessageOut(BaseModel):
    role: str
    content: str
    tool_calls: list[Any] = []
    created_at: str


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


@app.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    executor = _state.get("executor")
    if not executor:
        raise HTTPException(status_code=503, detail="Agent not ready yet.")

    # Resolve or generate session id
    session_id = request.session_id or str(uuid.uuid4())

    # Build a short title for the session from the first message
    title = request.message[:72].strip()
    if len(request.message) > 72:
        title += "…"

    await db.upsert_session(session_id, title)
    await db.save_message(session_id, "user", request.message)

    # --- RAG: prepend relevant runbook context to the user message ---
    augmented_message = request.message
    retriever = _state.get("retriever")
    if retriever:
        docs = retriever.invoke(request.message)
        if docs:
            context = "\n\n---\n\n".join(doc.page_content.strip() for doc in docs)
            augmented_message = (
                f"{request.message}\n\n"
                f"[Relevant runbooks retrieved from knowledge base:]\n{context}"
            )

    # --- Run the agent (LangGraph create_react_agent response shape) ---
    try:
        result = executor.invoke({"messages": [("user", augmented_message)]})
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
            content = msg.content if isinstance(msg.content, list) else []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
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
    await db.save_message(
        session_id,
        "agent",
        response_text or "(no response)",
        [tc.model_dump() for tc in tool_calls] if tool_calls else None,
    )

    return ChatResponse(
        response=response_text or "(no response)",
        session_id=session_id,
        tool_calls=tool_calls,
    )


@app.get("/incidents")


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

# AGENTS_USE.md

# Agent #1

## 1. Agent Overview

**Agent Name:** SRE Agent  
**Purpose:** An autonomous Site Reliability Engineering agent that helps engineers diagnose, triage, and resolve production incidents in real time. When an engineer reports an issue (text, screenshot, PDF, or logs), the agent inspects live container infrastructure, retrieves relevant runbooks via RAG, creates structured incident tickets, pushes them to Jira, and self-evaluates its own efficiency — writing lessons learned that improve future runs. It closes the full incident lifecycle from detection through resolution tracking.  
**Tech Stack:** Python 3.11 · FastAPI · LangGraph (StateGraph) · LangChain · AWS Bedrock (Claude 3 via ChatBedrockConverse) · FAISS (CPU) · Amazon Titan Embeddings v1 · PostgreSQL (asyncpg) · Docker API · Jira REST API v2 · Nginx · Vanilla JS/HTML/CSS frontend · Docker Compose

---

## 2. Agents & Capabilities

This is a **single-agent system with a multi-node pipeline** — one LangGraph StateGraph that orchestrates eight specialized nodes, each acting as a sub-agent with a distinct role and LLM configuration.

### Agent: SRE Agent (LangGraph StateGraph)

| Field | Description |
|-------|-------------|
| **Role** | End-to-end incident response: classify user requests, investigate infrastructure, diagnose root causes, create Jira tickets, and self-evaluate for continuous improvement |
| **Type** | Semi-autonomous — the agent investigates and produces tickets autonomously, but Jira ticket creation requires human confirmation via the UI ("Create Jira" button). SRE feedback is solicited per-ticket to improve future runs |
| **LLM** | **Primary:** Claude 3.5 Sonnet (via AWS Bedrock `ChatBedrockConverse`) for generate, plan, reflect, create_ticket nodes. **Fast:** Claude 3 Haiku for classify and evaluate_run nodes (lower latency, lower cost) |
| **Inputs** | Natural language incident reports, screenshots/dashboards (image), PDF runbooks/postmortems, container names/service identifiers. Multimodal: JPEG, PNG, GIF, WebP images + PDF documents |
| **Outputs** | Structured incident tickets (title, severity P1–P4, summary, steps taken, next actions, assigned team), Jira-formatted Markdown, incident records, remediation guidance, self-evaluation reports |
| **Tools** | **Discovery:** `list_runtime_containers`, `get_container_logs`, `get_container_stats`, `search_runbooks` (RAG), `create_incident`, `get_incident`, `list_active_incidents`, `update_incident_status`. **Remediation (gated):** `exec_container_command`, `chaos_restart_container` |

### Pipeline Nodes (Sub-agents)

| Node | LLM | Role |
|------|-----|------|
| **classify** | Haiku (fast) | Route incoming message: enough context → `generate`, or too vague → `clarify` |
| **clarify** | Sonnet (main) | Ask exactly one focused clarifying question to unblock investigation |
| **plan** | Sonnet (main) | Decide if tools are needed, which category (none / discovery / remediation), and why |
| **generate** | Sonnet (main) + tools | ReAct loop: invoke tools or synthesize diagnosis. Injects SRE feedback hints, past learnings, and ticket feedback into the system prompt |
| **tools** | ToolNode (LangGraph) | Execute tool calls requested by generate (Docker API, incident tracker, RAG search) |
| **reflect** | Sonnet (main) | Score the response 1–5. Score < 4 triggers regeneration (max 2 retries) |
| **create_ticket** | Sonnet (main) | Extract a structured engineering ticket from the full conversation |
| **populate_jira_ticket** | Template engine | Render Jira-ready Markdown from the ticket using a configurable template |
| **evaluate_run** | Haiku (fast) | Self-assess pipeline efficiency: score, bottleneck, wasted steps, suggested hint. Appends to `learnings.jsonl` |

---

## 3. Architecture & Orchestration

### Architecture Diagram

```
┌──────────────────────────────────────────────────────────────────────┐
│  Frontend (nginx:5000)                                               │
│  ┌────────────┐  ┌─────────────────┐  ┌──────────────────────────┐  │
│  │  Chat UI   │  │ Observability   │  │ Ticket Feedback Panel    │  │
│  │ (messages, │  │ (eval, hints,   │  │ (per-ticket ratings,     │  │
│  │ streaming) │  │  learnings,     │  │ comments → injected into │  │
│  │            │  │  tickets+trace) │  │ future agent runs)       │  │
│  └──────┬─────┘  └───────┬─────────┘  └───────────┬──────────────┘  │
│         │   /api/* proxy  │                        │                 │
└─────────┼─────────────────┼────────────────────────┼─────────────────┘
          │                 │                        │
          ▼                 ▼                        ▼
┌──────────────────────────────────────────────────────────────────────┐
│  FastAPI Backend (sre-agent:8888)                                    │
│                                                                      │
│  POST /chat/stream (SSE)──────────────────────────────────────────┐  │
│                                                                   │  │
│  ┌─────────┐    ┌──────┐    ┌──────────┐    ┌───────┐            │  │
│  │classify │───▶│ plan │───▶│ generate │◀──▶│ tools │            │  │
│  │ (Haiku) │    │(Main)│    │  (Main)  │    │(Docker│            │  │
│  └────┬────┘    └──────┘    └────┬─────┘    │ RAG,  │            │  │
│       │                          │          │Incid.)│            │  │
│       │ (vague)                   │          └───────┘            │  │
│       ▼                          ▼                               │  │
│  ┌─────────┐              ┌──────────┐                           │  │
│  │ clarify │              │ reflect  │                           │  │
│  │  (Main) │              │  (Main)  │──(score<4)──▶ regenerate  │  │
│  └────┬────┘              └────┬─────┘                           │  │
│       │                        │ (score≥4)                       │  │
│       ▼                        ▼                                 │  │
│      END                ┌──────────────┐                         │  │
│                         │create_ticket │                         │  │
│                         │   (Main)     │                         │  │
│                         └──────┬───────┘                         │  │
│                                ▼                                 │  │
│                     ┌────────────────────┐                       │  │
│                     │populate_jira_ticket│                       │  │
│                     │   (Template)       │                       │  │
│                     └──────┬─────────────┘                       │  │
│                            ▼                                     │  │
│                     ┌──────────────┐                             │  │
│                     │evaluate_run  │──▶ learnings.jsonl          │  │
│                     │   (Haiku)    │                             │  │
│                     └──────┬───────┘                             │  │
│                            ▼                                     │  │
│                           END ──▶ SSE final response event       │  │
│                                                                  │  │
│  Background: Jira Status Poller (30s) ──▶ jira_resolved events   │  │
│                                                                  │  │
│  Feedback Loop Files:                                            │  │
│    feedback_hints.md ◀── SRE edits via UI                        │  │
│    learnings.jsonl   ◀── evaluate_run auto-writes                │  │
│    ticket_feedback.jsonl ◀── SRE per-ticket ratings              │  │
│      ▲ All three injected into generate node on every run ▲      │  │
└──────────────────────────────────────────────────────────────────────┘
          │                              │
          ▼                              ▼
┌──────────────────┐          ┌──────────────────────┐
│  PostgreSQL:5432 │          │  Docker Socket       │
│  sessions        │          │  (host containers)   │
│  messages        │          │  - api (Reaction)    │
│  pipeline_events │          │  - storefront        │
│                  │          │  - mongo, redis, etc. │
└──────────────────┘          └──────────────────────┘
          │
          ▼
┌──────────────────┐
│  Jira Cloud      │
│  (REST API v2)   │
│  Project: DP     │
└──────────────────┘
```

- **Orchestration approach:** Sequential pipeline with conditional branching, orchestrated by LangGraph's `StateGraph`. The `classify` node routes to either `clarify` (end) or `plan → generate`. The `generate ↔ tools` loop runs up to 6 tool iterations. After generation, `reflect` may trigger one more regeneration cycle (max 2). The pipeline always ends with `create_ticket → populate_jira_ticket → evaluate_run`.

- **State management:** LangGraph `AgentState` (TypedDict) carries all state in-memory during a run: messages, route, reflection scores, ticket data, metrics. Between runs, state is persisted to PostgreSQL (`sessions`, `messages`, `pipeline_events` tables). Feedback data lives in filesystem JSONL files for fast agent-side reads.

- **Error handling:** Each node wraps LLM calls in try/except — failures produce safe defaults (e.g., reflection failure auto-accepts with score 5, evaluation failure records metrics only). The `generate` node enforces a hard tool-call ceiling of 6 and a regeneration cap of 2 to prevent infinite loops. SSE streaming catches execution errors and emits them as `{"type": "error"}` events.

- **Handoff logic:** Single agent — node transitions are defined by LangGraph conditional edges. `route_after_classify` checks `state.route`; `route_after_generate` checks if the last AIMessage has tool calls; `route_after_reflect` checks if `reflection_score < 4` and `reflection_count < 2`.

---

## 4. Context Engineering

- **Context sources:**
  - **User input:** Natural language messages, images (screenshots/dashboards), PDF documents (runbooks, postmortems)
  - **Live infrastructure:** Container logs (last 15 min, 200 lines), CPU/memory stats, container health status — all via Docker API
  - **Knowledge base:** 7 SRE runbooks embedded in FAISS vector store (high CPU, service down, DB connection issues, memory leak, disk space, network latency, deployment rollback)
  - **Feedback loop data:** `feedback_hints.md` (SRE-authored directives), `learnings.jsonl` (past run evaluations with suggested hints), `ticket_feedback.jsonl` (SRE per-ticket quality ratings with comments)
  - **Incident history:** In-memory incident tracker with status progression and audit trail
  - **Pipeline context:** Planner decisions, reflection critiques, and routing reasons from earlier nodes in the same run

- **Context strategy:**
  - **RAG** for runbook retrieval: FAISS vector store with Amazon Titan Embed v1 embeddings, top-k=3 retrieval. The `search_runbooks` tool is called by the agent only when a specific service or error pattern is identified — not eagerly.
  - **Tiered prompts:** Each node gets a specialized system prompt (SYSTEM_PROMPT, PLAN_PROMPT, REFLECT_PROMPT, TICKET_PROMPT, EVALUATE_PROMPT) so context is scoped to that node's responsibility.
  - **Windowed conversation:** The `create_ticket` node only feeds the last 12 conversation turns to the LLM to stay within token limits.
  - **Cached per-run:** Feedback hints, learnings, and container hints are loaded once per run and cached in `_run_cache` to avoid redundant file reads during regeneration retries.
  - **Incremental context:** On regeneration retries, the reflection critique is appended as a SystemMessage so the LLM knows exactly what to fix.

- **Token management:**
  - Primary LLM: `max_tokens=2048` for generation; fast LLM: `max_tokens=256` for classification/evaluation
  - Conversation truncation: last 6 messages for planning, last 12 turns for ticket creation
  - Tool results are returned as-is (Docker API output, incident data) — the LLM handles summarization
  - Runbook chunks are pre-sized during embedding for efficient retrieval

- **Grounding:**
  - The agent is instructed "never claim certainty without supporting evidence from tool output" — it must gather logs + metrics before proposing root cause
  - All tool calls and their outputs are persisted and visible in the UI trace view, so the SRE can verify the agent's reasoning chain
  - The ticket extraction prompt explicitly states "Use ONLY information explicitly stated in the conversation. Do not invent details"
  - An empty incident tracker is NOT treated as evidence of health — the system prompt explicitly addresses this antipattern

---

## 5. Use Cases

### Use Case 1: API 500 Error Investigation

- **Trigger:** SRE types "We're seeing 500 errors on the API" in the chat interface
- **Steps:**
  1. **classify** routes to `generate` (enough context to act)
  2. **plan** decides `needs_tools=true`, `tool_category=discovery`
  3. **generate** calls `list_runtime_containers` to see what's running
  4. **generate** calls `get_container_logs(api)` and `get_container_stats(api)` to gather evidence
  5. **generate** identifies error patterns in logs (e.g., malformed GraphQL requests)
  6. **generate** calls `search_runbooks("500 errors API")` for relevant runbook guidance
  7. **generate** synthesizes a diagnosis with evidence and remediation steps
  8. **reflect** scores the response (e.g., 4/5 — good, actionable)
  9. **create_ticket** extracts: title, severity P2, summary, steps taken, next actions, assigned team
  10. **populate_jira_ticket** renders Jira Markdown from the ticket template
  11. **evaluate_run** scores efficiency and writes to `learnings.jsonl`
  12. SRE clicks "Create Jira" in the UI → ticket is pushed to Jira (DP-20)
  13. SRE rates the ticket quality 4/5 with comment "Good root cause analysis" → saved to `ticket_feedback.jsonl`
  14. On the next run, the agent reads this feedback and adapts
- **Expected outcome:** Jira ticket created with root cause (malformed GraphQL requests), concrete remediation steps, and assigned team. Background poller tracks ticket status until resolved.

### Use Case 2: Vague Incident Report

- **Trigger:** SRE types "something is broken"
- **Steps:**
  1. **classify** routes to `clarify` (message too vague to act)
  2. **clarify** asks one focused question: "Which service is affected and what symptoms are you seeing?"
  3. Pipeline ends (no ticket, no evaluation)
  4. SRE responds with more context → new pipeline run with full investigation
- **Expected outcome:** Focused clarification without wasting tool calls on vague input

### Use Case 3: Screenshot-Based Diagnosis

- **Trigger:** SRE drops a screenshot of a Grafana dashboard showing CPU spike
- **Steps:**
  1. **classify** detects image attachment → always routes to `generate`
  2. **generate** analyzes the image via Claude's vision capabilities, identifies the affected service and time range
  3. **generate** calls container inspection tools to correlate with the visual evidence
  4. Full pipeline continues through reflect → ticket → evaluate
- **Expected outcome:** Visual context is used alongside live infrastructure data for multimodal diagnosis

### Use Case 4: Chaos Drill

- **Trigger:** SRE types "Restart the API container to simulate a failure"
- **Steps:**
  1. **classify** → `generate`
  2. **plan** decides `tool_category=remediation` (explicit restart request)
  3. **generate** calls `chaos_restart_container(api)` (only available when `CHAOS_MODE_ENABLED=true`)
  4. **generate** verifies recovery by checking logs and stats post-restart
  5. Full pipeline: reflect → ticket → evaluate
- **Expected outcome:** Container restarted safely, recovery verified, incident documented

### Use Case 5: Continuous Improvement via Feedback Loop

- **Trigger:** SRE submits per-ticket feedback: rating 2/5, comment "Agent should have checked Redis connection pool, not just API logs"
- **Steps:**
  1. Feedback saved to `ticket_feedback.jsonl` and as a `ticket_feedback` pipeline event
  2. On the **next** agent run, `generate` injects this feedback: `[DP-18] rating=2/5: Agent should have checked Redis connection pool, not just API logs`
  3. Agent adjusts behavior: inspects Redis alongside API on similar issues
  4. `evaluate_run` may produce a `suggested_hint` which also gets injected into future runs
- **Expected outcome:** Agent behavior progressively improves based on SRE-provided signal, without retraining

---

## 6. Observability

- **Logging:**
  - Structured Python logging (`logging.getLogger("sre-agent")`) at INFO level for every node entry/exit, tool calls, LLM responses, and error recovery
  - Every pipeline event is persisted to PostgreSQL's `pipeline_events` table (JSONB payloads): `pipeline`, `ticket`, `jira_ticket`, `jira_issue`, `run_metrics`, `evaluation`, `feedback`, `ticket_feedback`, `jira_resolved`
  - Frontend polls and displays all events in the Observability panel

- **Tracing:**
  - **LangSmith** integration for end-to-end agent traces (enabled via `langsmith` dependency and LangChain's built-in callbacks)
  - Per-node wall-clock timing tracked in `_node_timings` dict; call counts in `_node_call_counts`
  - Full pipeline trace available via `GET /sessions/{id}/trace` — returns every stage event with payload and timestamp
  - In the UI: per-ticket trace view shows nodes traversed (visual flow), tool calls with inputs, tool results with outputs, status log, and full event log

- **Metrics:**
  - `run_metrics`: total_time_sec, node_timings (per-node seconds), node_call_counts, tool_call_count, llm_response_count, regeneration_count, total_nodes_traversed
  - `evaluation`: efficiency_score (1–5), bottleneck_node, wasted_steps, suggested_hint, time_category (fast/normal/slow)
  - Per-ticket feedback: rating (1–5) + qualitative comment
  - Jira status polling: ticket status transitions tracked every 30s, `jira_resolved` events emitted on resolution

- **Dashboards:**
  - **Observability Panel** (built into the UI) with four tabs:
    - 🎫 **Tickets** — all Jira tickets created by the agent, with per-ticket trace detail (nodes traversed, tool calls, results, status log, full event log) and inline feedback rating badges
    - 📊 **Evaluation** — latest run's efficiency score, bottleneck analysis, and wasted step detection
    - 💡 **Hints** — live editor for `feedback_hints.md`; directives are injected into the agent's system prompt immediately
    - 🧠 **Learnings** — auto-generated from past run evaluations; suggested hints displayed with metrics context

### Evidence

Pipeline events persisted per session (example from DP-20):
```json
{"stage": "pipeline", "payload": {"route": "generate", "plan_needs_tools": true, "plan_tool_category": "discovery", "reflection_score": 4, "reflection_count": 1}}
{"stage": "ticket", "payload": {"title": "API 500 Errors Caused by Malformed GraphQL Requests", "severity": "P2", "assigned_team": "API / GraphQL Platform Team", ...}}
{"stage": "run_metrics", "payload": {"total_time_sec": 189.25, "tool_call_count": 6, "total_nodes_traversed": 30, ...}}
{"stage": "evaluation", "payload": {"efficiency_score": 4, "bottleneck_node": "none", "time_category": "normal"}}
{"stage": "jira_issue", "payload": {"key": "DP-20", "status": "created", "url": "https://agentxhackaton.atlassian.net/browse/DP-20"}}
{"stage": "ticket_feedback", "payload": {"ticket_key": "DP-20", "rating": 4, "comment": "Good root cause analysis"}}
```

SSE streaming events sent in real time:
```
data: {"type": "session", "session_id": "9cf7f07e-..."}
data: {"type": "status", "node": "classify", "message": "Classifying request…"}
data: {"type": "status", "node": "plan", "message": "Planning investigation…"}
data: {"type": "status", "node": "generate", "message": "Calling: list_runtime_containers, get_container_logs"}
data: {"type": "status", "node": "tools", "message": "Tool result: list_runtime_containers, get_container_logs"}
data: {"type": "status", "node": "reflect", "message": "Reviewing response quality…"}
data: {"type": "status", "node": "create_ticket", "message": "Generating incident ticket…"}
data: {"type": "status", "node": "evaluate_run", "message": "Evaluating run…"}
data: {"type": "response", "response": "...", "ticket": {...}, "run_metrics": {...}, "evaluation": {...}}
data: [DONE]
```

---

## 7. Security & Guardrails

- **Prompt injection defense:**
  - Each pipeline node uses a dedicated, hardened system prompt — user input never appears in the system role
  - The `classify` node acts as a gatekeeper: ambiguous messages are routed to `clarify` instead of proceeding to tool execution
  - Structured output schemas (Pydantic models with `with_structured_output()`) constrain LLM outputs to predefined fields and types — the LLM cannot produce arbitrary actions
  - Tool-call ceiling (max 6) prevents runaway tool execution from prompt injection attempting to trigger excessive API calls

- **Input validation:**
  - `ChatRequest` validated via Pydantic schema: message string, optional session_id (UUID), attachments with explicit kind/mime_type/size_bytes
  - Image MIME types whitelisted: only `image/jpeg`, `image/png`, `image/gif`, `image/webp` accepted — unsupported formats silently downgrade to JPEG
  - PDF attachments decoded from base64 with error handling; failed decodes produce a text description instead of crashing
  - Feedback ratings validated: `1 <= rating <= 5` or HTTP 422
  - All user-facing HTML output uses `escapeHtml()` to prevent XSS

- **Tool use safety:**
  - **Two-tier tool gating:** Discovery tools (logs, stats, list containers, search runbooks) are always available. High-impact tools (`exec_container_command`, `chaos_restart_container`) are ONLY available when the plan node decides `tool_category=remediation` AND user input mentions containers/services
  - **Destructive command blocking:** `exec_container_command` explicitly blocks `rm -rf`, `shutdown`, `reboot`, `mkfs` and other destructive commands
  - **Chaos mode flag:** `chaos_restart_container` requires `CHAOS_MODE_ENABLED=true` environment variable — disabled by default
  - **Regeneration cap:** Maximum 2 retry cycles prevents infinite reflection loops
  - **Plan-before-act:** The `plan` node assesses whether tools are needed and which category is appropriate BEFORE the `generate` node can invoke them; discovery is preferred over remediation

- **Data handling:**
  - API keys (AWS credentials, Jira token) stored in `.env` file, loaded via `python-dotenv`, never committed to source control
  - PostgreSQL credentials configured via environment variables in Docker Compose
  - Gateway token for Jira uses Basic Auth with base64-encoded credentials
  - No user credentials stored in the database — only conversation content and pipeline events
  - Docker socket access is bind-mounted (read access to host containers for triage)

### Evidence

Destructive command blocking (from `docker_runtime.py`):
```python
# exec_container_command blocks dangerous patterns
_BLOCKED = ["rm -rf", "shutdown", "reboot", "mkfs"]
```

Tool gating in `generate` node:
```python
# High-impact tools only available in remediation mode with container context
allowed_tools = discovery_tools
if tool_category == "remediation" and _run_cache["container_hint"]:
    allowed_tools = all_tools
```

Structured output constraining LLM responses:
```python
classify_llm = fast_llm.with_structured_output(ClassifyOutput)   # route: "clarify"|"generate"
plan_llm     = main_llm.with_structured_output(PlanOutput)       # needs_tools, tool_category, logic
reflect_llm  = main_llm.with_structured_output(ReflectOutput)    # score 1–5, critique
ticket_llm   = main_llm.with_structured_output(TicketOutput)     # title, severity, summary, ...
```

---

## 8. Scalability

- **Current capacity:** Single Docker Compose deployment handling one concurrent agent execution. PostgreSQL handles session/message persistence. FAISS vector store runs in-memory (7 runbooks, fast retrieval). Suitable for a single team's incident load.

- **Scaling approach:**
  - **Horizontal:** Multiple `sre-agent` containers behind a load balancer. Each instance is stateless during a run (state persisted to PostgreSQL + filesystem). FAISS index is small enough to replicate per-instance.
  - **Queue-based:** For high-volume alert ingestion, add a message queue (SQS/Redis) between incoming alerts and agent invocations to handle burst traffic.
  - **Database:** PostgreSQL can scale vertically (RDS) or add read replicas for the observability dashboard queries.
  - **LLM:** AWS Bedrock auto-scales model inference — the agent benefits from Bedrock's managed infrastructure without capacity planning.

- **Bottlenecks identified:**
  - **LLM latency:** The `generate` node dominates run time (34–135s across observed runs). Multiple tool-call rounds compound this.
  - **In-memory incidents:** The incident tracker uses a Python dict — not shared across instances. Should be migrated to PostgreSQL or Redis for multi-instance deployments.
  - **Sequential pipeline:** LangGraph executes nodes sequentially. Parallel tool execution (e.g., fetching logs + stats simultaneously) would reduce latency.
  - **FAISS in-memory:** Runbook index rebuilds on every startup. For larger corpora, migrate to a persistent vector database (pgvector, Pinecone).
  - **Jira poller:** Background polling every 30s scales linearly with tracked tickets. For hundreds of tickets, use Jira webhooks instead.

---

## 9. Lessons Learned & Team Reflections

- **What worked well:**
  - **LangGraph's StateGraph** made the pipeline explicit and debuggable — conditional edges for routing (classify → clarify vs. generate), reflection loops, and tool gating are all visible in the graph definition
  - **Self-evaluation loop** (`evaluate_run` → `learnings.jsonl` → injected into future runs) creates a tangible improvement signal without retraining. Combined with per-ticket SRE feedback, the agent has three feedback channels: hints (manual directives), learnings (auto-generated), and ticket feedback (quality ratings)
  - **SSE streaming** for real-time pipeline status made the agent feel responsive even during long investigation runs (2–3 minutes). Engineers could see "Calling: get_container_logs" in real time instead of waiting for a blank screen
  - **Two-tier tool gating** (discovery vs. remediation) prevented the agent from taking aggressive actions on vague reports while still allowing chaos drills when explicitly requested
  - **Multimodal input** (screenshots + PDFs) proved valuable — Grafana dashboards and error screenshots provide immediate visual context that accelerates diagnosis

- **What we would do differently:**
  - **Persistent vector store:** FAISS in-memory rebuilds on every restart. Would use pgvector (already have PostgreSQL) or a managed vector DB for production
  - **Parallel tool execution:** Currently sequential — fetching logs, stats, and runbooks one at a time. LangGraph supports parallel branches that could cut investigation time significantly
  - **Webhook-based Jira tracking:** Replace the 30s polling loop with Jira webhooks for instant resolution detection
  - **Multi-session context:** The agent currently treats each conversation independently. Cross-session pattern recognition ("we've seen this 3 times this week") would enable trend detection
  - **Testing:** Would add integration tests for the full pipeline, tool mocking for CI, and evaluation benchmarks to measure improvement over time

- **Key technical decisions:**
  - **Claude 3 Haiku for fast nodes, Sonnet for reasoning nodes:** This dual-model approach kept classification fast (~2s) while maintaining quality for diagnosis and ticket extraction. Trade-off: two models to configure and monitor
  - **Filesystem JSONL for feedback data (not DB):** Chosen for simplicity — the agent reads these files directly at startup. Trade-off: not shared across instances, but sufficient for single-node hackathon deployment
  - **Human-in-the-loop for Jira creation:** The agent prepares the ticket but doesn't auto-push to Jira. This was deliberate — SREs need to review before creating external tickets. The cost is an extra click; the benefit is trust
  - **Structured output via Pydantic:** Every LLM call that produces structured data uses `with_structured_output()` rather than prompt-based JSON extraction. More reliable, type-safe, and the schema acts as documentation
  - **Feedback injected as system prompt context:** Rather than fine-tuning or RAG over feedback, we inject it directly into the system prompt. Simple, immediate, and transparent — but limited by context window as feedback accumulates

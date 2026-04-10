# SRE Agent — AI-Powered Incident Response for E-Commerce

An autonomous Site Reliability Engineering agent that diagnoses, triages, and resolves production incidents in real time. Built on AWS Bedrock (Claude 3.5 Sonnet + Claude 3 Haiku), LangGraph, and a RAG-powered runbook knowledge base — deployed alongside a live Reaction Commerce stack as the monitored application.

## Project Summary

When an SRE reports an issue — text, screenshot, or PDF — the agent autonomously inspects live container infrastructure, retrieves matching runbooks via vector search, produces a root-cause diagnosis, generates a structured Jira ticket, and self-evaluates its own efficiency. Feedback from past runs and per-ticket SRE ratings are injected back into the agent's system prompt, creating a continuous improvement loop without retraining.

**Key capabilities:**

- **Multimodal incident intake** — text, screenshots (Grafana dashboards, error pages), PDF runbooks
- **Live infrastructure inspection** — container logs, CPU/memory stats, health checks via Docker API
- **RAG runbook retrieval** — FAISS vector store with 7 SRE runbooks, Amazon Titan embeddings
- **Structured ticket generation** — severity (P1–P4), root cause, steps taken, next actions, assigned team
- **Jira integration** — one-click push to Jira Cloud with background status polling
- **Self-evaluation** — efficiency scoring, bottleneck detection, automatic lesson extraction
- **Per-ticket feedback loop** — SRE star ratings and comments fed into future agent runs
- **Chaos engineering** — controlled fault injection scripts to generate real incidents for testing

## Architecture Overview

```
┌───────────────────────────────────────────────────────────────┐
│  Chat Interface (nginx · port 5000)                           │
│  ┌──────────┐  ┌──────────────┐  ┌─────────────────────────┐ │
│  │ Chat UI  │  │ Observability│  │ Per-Ticket Feedback      │ │
│  │ (SSE     │  │ (tickets,    │  │ (star ratings, comments  │ │
│  │ streaming│  │  eval, hints,│  │  → injected into future  │ │
│  │  + multi-│  │  learnings,  │  │    agent runs)           │ │
│  │  modal)  │  │  traces)     │  │                          │ │
│  └────┬─────┘  └──────┬───────┘  └────────────┬─────────────┘ │
│       └───────────────/api/* proxy────────────┘               │
└───────────────────────────┬───────────────────────────────────┘
                            │
                            ▼
┌───────────────────────────────────────────────────────────────┐
│  SRE Agent (FastAPI · port 8888)                              │
│                                                               │
│  LangGraph Pipeline:                                          │
│                                                               │
│  classify ──┬──▶ plan ──▶ generate ◀──▶ tools ──▶ reflect    │
│  (Haiku)    │    (Sonnet)  (Sonnet)     │          (Sonnet)   │
│             │                           │             │       │
│             ▼                    ┌──────┴──────┐      │       │
│          clarify                 │ Docker API  │   (score≥4)  │
│          (Sonnet)                │ RAG Search  │      │       │
│             │                    │ Incidents   │      ▼       │
│            END                   └─────────────┘ create_ticket│
│                                                   (Sonnet)    │
│                                                      │        │
│                                              populate_jira    │
│                                               (Template)      │
│                                                      │        │
│                                              evaluate_run     │
│                                               (Haiku)         │
│                                                      │        │
│  Feedback files loaded per run:                     END       │
│    feedback_hints.md  (SRE directives)                        │
│    learnings.jsonl    (auto-generated lessons)                │
│    ticket_feedback.jsonl (per-ticket SRE ratings)             │
└──────────┬──────────────────┬─────────────────────────────────┘
           │                  │
     ┌─────▼──────┐    ┌─────▼──────────────────────────┐
     │ PostgreSQL │    │ Docker Socket (host containers) │
     │ sessions   │    │  api (Reaction Commerce 4.2.7)  │
     │ messages   │    │  storefront (React/Vite)        │
     │ pipeline   │    │  mongo, redis, maildev          │
     │ events     │    └────────────────────────────────┘
     └─────┬──────┘
           │
     ┌─────▼──────┐
     │ Jira Cloud │
     │ (REST v2)  │
     └────────────┘
```

### Tech Stack

| Layer | Technology |
|-------|-----------|
| Orchestration | LangGraph StateGraph (8 nodes, conditional routing) |
| LLMs | Claude 3.5 Sonnet (reasoning) + Claude 3 Haiku (fast classification) via AWS Bedrock |
| RAG | FAISS in-memory + Amazon Titan Embed Text v1 · 7 SRE runbooks |
| Backend | FastAPI · uvicorn · asyncpg |
| Database | PostgreSQL 16 (sessions, messages, pipeline events as JSONB) |
| Frontend | Vanilla JS/HTML/CSS · nginx reverse proxy |
| Monitoring target | Reaction Commerce 4.2.7 · MongoDB 5.0 · Redis 7 |
| Ticket tracking | Jira Cloud REST API v2 (Basic Auth) |
| Tracing | LangSmith (optional) |
| Infrastructure | Docker Compose (8 services) |

### Pipeline Nodes

| Node | LLM | Purpose |
|------|-----|---------|
| **classify** | Haiku | Route: enough context → `generate`, vague → `clarify` |
| **clarify** | Sonnet | Ask one focused question to unblock investigation |
| **plan** | Sonnet | Decide if tools are needed and which category (discovery / remediation) |
| **generate** | Sonnet + tools | ReAct loop: inspect containers, search runbooks, synthesize diagnosis (max 6 tool calls) |
| **reflect** | Sonnet | Score response 1–5; score < 4 triggers regeneration (max 2 retries) |
| **create_ticket** | Sonnet | Extract structured ticket from conversation |
| **populate_jira_ticket** | Template | Render Jira-ready Markdown |
| **evaluate_run** | Haiku | Self-assess efficiency, write lessons to `learnings.jsonl` |

### Tools

| Tool | Category | Description |
|------|----------|-------------|
| `list_runtime_containers` | Discovery | List all running Docker containers with status |
| `get_container_logs` | Discovery | Fetch last 200 lines / 15 min of container logs |
| `get_container_stats` | Discovery | CPU, memory, network I/O for a container |
| `search_runbooks` | Discovery | RAG vector search over 7 SRE runbooks |
| `create_incident` | Discovery | Create an incident record (P1–P4 severity) |
| `get_incident` / `list_active_incidents` | Discovery | Query incident tracker |
| `update_incident_status` | Discovery | Progress incident through status workflow |
| `exec_container_command` | Remediation | Run a command inside a container (destructive commands blocked) |
| `chaos_restart_container` | Remediation | Restart a container (requires `CHAOS_MODE_ENABLED=true`) |

> Remediation tools are **gated** — only available when the plan node decides `tool_category=remediation` AND a container context is detected.

## Setup Instructions

### Prerequisites

- **Docker Desktop** with Compose v2
- **AWS account** with Bedrock model access for Claude 3.5 Sonnet + Claude 3 Haiku in `us-west-2`
- **Python 3.10+** (only for chaos scripts — the agent runs in Docker)

### 1. Configure credentials

```bash
cp .env.example .env
```

Edit `.env`:

```env
# Required
AWS_ACCESS_KEY_ID=AKIA...
AWS_SECRET_ACCESS_KEY=...
AWS_BEDROCK_REGION=us-west-2
BEDROCK_MODEL_ID=anthropic.claude-3-5-sonnet-20241022-v2:0
BEDROCK_FAST_MODEL_ID=anthropic.claude-3-haiku-20240307-v1:0

# Optional — Jira
JIRA_URL=https://your-org.atlassian.net/
JIRA_EMAIL=you@example.com
JIRA_API_TOKEN=...
JIRA_PROJECT_KEY=DP

# Optional — LangSmith tracing
LANGCHAIN_TRACING_V2=true
LANGCHAIN_API_KEY=lsv2_pt_...
LANGSMITH_PROJECT=your-project
```

### 2. Start the stack

```bash
docker compose up -d --build
```

This launches 8 services. Wait ~60–90 seconds for Mongo replica set init and Reaction startup.

### 3. Open the UI

| URL | Service |
|-----|---------|
| **http://localhost:5000** | SRE Agent Chat UI |
| http://localhost:8888 | Agent API (health, sessions, incidents) |
| http://localhost:3000 | Reaction Commerce API |
| http://localhost:4000 | Storefront |
| http://localhost:1080 | MailDev |

### 4. Run chaos scripts (generate real incidents)

```powershell
# Controlled chaos: traffic + container restarts (90s)
.\chaos_scripting\run_chaos.ps1

# Persistent 500 trigger: malformed GraphQL attacks (runs until Ctrl+C)
.\chaos_scripting\run_monitor.ps1
```

Then ask the agent: *"The storefront is returning 500 errors, investigate"*

Evidence logs are written to `chaos_scripting/output/`.

### 5. Rebuild after changes

```bash
docker compose up -d --build sre-agent chat-interface
```

Python changes in `agent_container/` hot-reload automatically (uvicorn `--reload`).

## Project Structure

```
hackaton_x/
├── .env.example               #   Template — copy to .env
├── .env                       #   Your credentials (gitignored)
├── agent_container/           # SRE Agent backend
│   ├── agent.py               #   LangGraph pipeline (8 nodes)
│   ├── main.py                #   FastAPI endpoints (chat, sessions, feedback, Jira)
│   ├── db.py                  #   PostgreSQL persistence (asyncpg)
│   ├── jira_utils.py          #   Jira REST API client
│   ├── feedback_hints.md      #   SRE-authored directives → injected into agent
│   ├── learnings.jsonl        #   Auto-generated lessons from past evaluations
│   ├── ticket_feedback.jsonl  #   Per-ticket SRE quality ratings
│   ├── tools/
│   │   ├── docker_runtime.py  #     5 Docker inspection/chaos tools
│   │   └── incidents.py       #     4 incident management tools
│   ├── rag/
│   │   └── knowledge_base.py  #     FAISS + Titan embeddings + 7 runbooks
│   └── Dockerfile
├── chat_interface/            # Frontend
│   ├── index.html             #   Main layout (chat + observability panel)
│   ├── app.js                 #   All UI logic (SSE, tickets, feedback, traces)
│   ├── style.css              #   Styling
│   └── nginx.conf             #   Reverse proxy (/api/* → sre-agent:8888)
├── chaos_scripting/           # Chaos engineering
│   ├── reaction_chaos.py      #   Traffic generation + container restart chaos
│   ├── monitor_500.py         #   Persistent 500 error trigger (7 attack vectors)
│   ├── run_chaos.ps1          #   PowerShell wrapper
│   ├── run_monitor.ps1        #   PowerShell wrapper
│   └── output/                #   JSONL evidence logs
├── storefront/                # Reaction Commerce storefront (monitored app)
├── docker-compose.yml         # Full stack (8 services)
├── AGENTS_USE.md              # Detailed agent architecture docs
├── SCALING.md                 # Scaling strategy and trade-offs
├── QUICKGUIDE.md              # 5-minute quick start
└── LICENSE
```

## Documentation

| Document | Description |
|----------|-------------|
| [QUICKGUIDE.md](QUICKGUIDE.md) | 5-minute setup guide |
| [AGENTS_USE.md](AGENTS_USE.md) | Full agent architecture, capabilities, context engineering, use cases, observability, security |
| [SCALING.md](SCALING.md) | Scaling dimensions, assumptions, trade-offs, deployment topology options |
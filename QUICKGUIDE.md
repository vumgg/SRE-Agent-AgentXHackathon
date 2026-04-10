# Quick Start Guide

Get the SRE Agent running locally in under 5 minutes. Everything runs via Docker Compose — no local Python, Node, or database installs required.

## Prerequisites

- **Docker Desktop** (with Docker Compose v2)
- **AWS account** with Bedrock model access enabled in `us-west-2` (Claude 3.5 Sonnet + Claude 3 Haiku)
- **Python 3.10+** (only needed for the chaos scripts — the agent itself runs in Docker)
- *Optional:* Jira Cloud project + API token (for ticket push)
- *Optional:* LangSmith API key (for tracing)

## 1. Clone & Configure

```bash
git clone <repo-url>
cd hackaton_x
```

Copy the example env file and fill in your credentials:

```bash
cp .env.example .env
```

Edit `.env` with your real values:

```env
# Required — AWS credentials with Bedrock access
AWS_ACCESS_KEY_ID=AKIA...
AWS_SECRET_ACCESS_KEY=...
AWS_BEDROCK_REGION=us-west-2

# Required — LLM models
BEDROCK_MODEL_ID=anthropic.claude-3-5-sonnet-20241022-v2:0
BEDROCK_FAST_MODEL_ID=anthropic.claude-3-haiku-20240307-v1:0

# Optional — Jira integration
JIRA_URL=https://your-org.atlassian.net/
JIRA_EMAIL=your_email@example.com
JIRA_API_TOKEN=your_jira_api_token
JIRA_PROJECT_KEY=YOUR_PROJECT_KEY

# Optional — LangSmith tracing
LANGCHAIN_TRACING_V2=true
LANGCHAIN_API_KEY=lsv2_pt_...
LANGSMITH_PROJECT=your-project-name
```

> **Security note:** `.env` is gitignored. Never commit credentials.

## 2. Start Everything

```bash
docker compose up -d --build
```

This launches all 8 services:

| Service | Port | What it does |
|---------|------|-------------|
| **chat-interface** | [localhost:5000](http://localhost:5000) | SRE Agent web UI |
| **sre-agent** | [localhost:8888](http://localhost:8888) | FastAPI backend (API, LangGraph pipeline) |
| **api** | [localhost:3000](http://localhost:3000) | Reaction Commerce API (monitored app) |
| **storefront** | [localhost:4000](http://localhost:4000) | Reaction storefront (monitored app) |
| **postgres** | localhost:5432 | Session, message, event persistence |
| **mongo** | localhost:27017 | Reaction data store |
| **redis** | localhost:6379 | Reaction cache |
| **maildev** | [localhost:1080](http://localhost:1080) | Dev email UI |

Wait for all services to be healthy (~60–90 seconds for first build):

```bash
docker compose ps
```

All services should show `Up` or `Up (healthy)`.

## 3. Open the Chat

Go to **http://localhost:5000** — you'll see the SRE Agent chat interface.

Try sending a message:

```
We're seeing 500 errors on the storefront
```

The agent will:
1. Classify your request
2. Plan an investigation (discovery tools)
3. Inspect live containers (logs, stats)
4. Search runbooks via RAG
5. Synthesize a diagnosis
6. Generate an incident ticket
7. Self-evaluate its performance

Watch the status indicators stream in real time as each pipeline node executes.

## 4. Run Chaos Scripts

The `chaos_scripting/` folder contains scripts that generate real incidents against the Reaction Commerce stack for the agent to investigate.

### Chaos Traffic (controlled fault injection)

Generates GraphQL traffic against the storefront while periodically restarting a target container to cause real 500 errors:

```powershell
# PowerShell
.\chaos_scripting\run_chaos.ps1

# Or directly with Python
python chaos_scripting/reaction_chaos.py --duration 90 --workers 5
```

Parameters:
- `-DurationSeconds 90` — how long to run (default: 90s)
- `-Workers 5` — concurrent traffic threads (default: 5)
- `-ChaosContainer hackaton_x-api-1` — container to restart for chaos
- `-EvidenceContainer hackaton_x-storefront-1` — container to monitor for impact

### Persistent 500 Trigger (stress test)

Fires malformed GraphQL requests **continuously** to trigger 500 errors until you stop it (Ctrl+C). Uses 7 different attack vectors (deep nesting, bad variables, huge payloads, null bombs, etc.):

```powershell
# PowerShell
.\chaos_scripting\run_monitor.ps1

# Or directly with Python
python chaos_scripting/monitor_500.py --workers 4 --report-every 10
```

Evidence is logged to `chaos_scripting/output/` as JSONL files with timestamps and HTTP status codes.

### Workflow: Run Chaos → Ask the Agent

1. Start one of the chaos scripts in a terminal
2. Open the chat UI at http://localhost:5000
3. Tell the agent: *"The storefront is returning 500 errors, investigate"*
4. Watch the agent inspect live container logs and diagnose the real issue
5. Review the generated Jira ticket
6. Rate the ticket quality with the feedback form (1–5 stars)

## 5. Explore the Observability Panel

Click the **Observability** tab (right side panel) to access:

| Tab | What it shows |
|-----|--------------|
| 🎫 **Tickets** | All Jira tickets created by the agent. Click a ticket to see the full trace: nodes traversed, tool calls with inputs/outputs, status log, and event timeline |
| 📊 **Evaluation** | Latest run's self-assessment: efficiency score, bottleneck node, wasted steps |
| 💡 **Hints** | Live editor for SRE directives — write instructions that get injected into the agent's next run |
| 🧠 **Learnings** | Auto-generated lessons learned from past evaluations |

## 6. Rebuild After Changes

When you modify agent or UI code:

```bash
# Rebuild only the services you changed
docker compose up -d --build sre-agent chat-interface

# Or rebuild everything
docker compose up -d --build
```

The `sre-agent` container mounts `./agent_container` as a volume with `uvicorn --reload`, so most Python changes take effect automatically without a rebuild.

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `sre-agent` exits immediately | Check `docker compose logs sre-agent` — usually a missing env var in `.env` |
| "Missing Jira environment variables" | Jira vars are optional. Agent works without them — you just can't push tickets to Jira |
| Storefront not loading | Wait 60–90s for Mongo replica set init. Check `docker compose logs mongo-init` |
| Bedrock `AccessDeniedException` | Enable Claude 3.5 Sonnet and Claude 3 Haiku in your AWS Bedrock console for `us-west-2` |
| Chaos scripts fail with `connection refused` | Ensure `storefront` is up: `docker compose ps storefront` |
| Port conflicts | Change ports in `docker-compose.yml` if 3000, 4000, 5000, or 8888 are in use |

## Project Layout

```
hackaton_x/
├── .env.example           # ← Copy to .env and fill in credentials
├── .env                   # ← Your credentials (gitignored)
├── agent_container/        # SRE Agent backend (FastAPI + LangGraph)
│   ├── agent.py            # LangGraph pipeline (8 nodes)
│   ├── main.py             # FastAPI endpoints
│   ├── db.py               # PostgreSQL persistence
│   ├── jira_utils.py       # Jira REST API integration
│   ├── tools/              # Docker runtime + incident tools
│   └── rag/                # FAISS + Titan embeddings + 7 runbooks
├── chat_interface/         # Frontend (nginx + vanilla JS/HTML/CSS)
│   ├── index.html
│   ├── app.js
│   ├── style.css
│   └── nginx.conf
├── chaos_scripting/        # Chaos engineering scripts
│   ├── reaction_chaos.py   # Controlled chaos traffic + container restarts
│   ├── monitor_500.py      # Persistent 500 error trigger (7 attack vectors)
│   ├── run_chaos.ps1       # PowerShell wrapper for chaos runner
│   ├── run_monitor.ps1     # PowerShell wrapper for 500 trigger
│   └── output/             # JSONL evidence logs
├── storefront/             # Reaction Commerce storefront (monitored app)
├── docker-compose.yml      # Full stack definition (8 services)
├── AGENTS_USE.md           # Detailed agent architecture documentation
├── SCALING.md              # Scaling strategy and trade-offs
└── README.md
```

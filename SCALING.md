# Scaling Strategy

## Current Architecture

The SRE Agent runs as a single Docker Compose stack with 8 services:

| Service | Role | Resource Profile |
|---------|------|-----------------|
| **sre-agent** | FastAPI + LangGraph pipeline | CPU-bound (LLM orchestration), I/O-bound (Bedrock API calls) |
| **chat-interface** | Nginx static + reverse proxy | Minimal (static files, proxying) |
| **postgres** | Session, message, event persistence | Disk + memory (JSONB queries) |
| **api** | Reaction Commerce (monitored app) | Variable (simulated production workload) |
| **storefront** | Next.js frontend (monitored app) | Variable |
| **mongo** | Reaction data store | Disk-heavy |
| **redis** | Reaction cache/sessions | Memory-bound |
| **maildev** | Dev email capture | Negligible |

In this configuration, one `sre-agent` instance handles one pipeline run at a time. Concurrent chat requests queue at the FastAPI level and are processed sequentially through LangGraph.

---

## Scaling Dimensions

### 1. Concurrent Agent Runs

**Assumption:** In a real SOC/NOC, multiple incidents arrive simultaneously — a single serial pipeline is insufficient.

**Approach:** Horizontal scaling of `sre-agent` behind a load balancer.

```
                    ┌─────────────────┐
                    │   Load Balancer  │
                    │  (ALB / Nginx)   │
                    └────┬───┬───┬────┘
                         │   │   │
              ┌──────────┘   │   └──────────┐
              ▼              ▼              ▼
        ┌───────────┐ ┌───────────┐ ┌───────────┐
        │ sre-agent │ │ sre-agent │ │ sre-agent │
        │ instance 1│ │ instance 2│ │ instance 3│
        └─────┬─────┘ └─────┬─────┘ └─────┬─────┘
              │              │              │
              └──────────────┼──────────────┘
                             ▼
                    ┌─────────────────┐
                    │   PostgreSQL    │
                    │  (shared state) │
                    └─────────────────┘
```

**Why it works:** Each agent instance is stateless during a run — all durable state (sessions, messages, pipeline events) is persisted to PostgreSQL. The in-memory `_run_cache` is scoped to a single request and discarded after. No shared mutable state between instances.

**What needs to change:**
- Incident tracker (`incidents.py`) uses an in-memory Python dict → migrate to PostgreSQL or Redis
- Jira background poller runs per-instance → centralize to one poller or use Jira webhooks
- Feedback JSONL files are local filesystem → move to PostgreSQL or a shared volume
- SSE connections are stateful (client ↔ specific instance) → use sticky sessions or session-aware routing

### 2. LLM Throughput

**Assumption:** AWS Bedrock is the primary bottleneck. Each pipeline run makes 4–10 LLM calls (classify, plan, generate × tool rounds, reflect, create_ticket, evaluate_run). A single run takes 30–180 seconds depending on complexity.

**Technical decisions:**

| Decision | Rationale |
|----------|-----------|
| **Dual-model strategy** (Haiku for classify/evaluate, Sonnet for reasoning) | Haiku responds in ~1–2s vs. Sonnet's 5–15s. Classification and evaluation don't need deep reasoning — using the fast model cuts 10–20s per run |
| **Tool-call ceiling (max 6)** | Prevents runaway investigation loops. Most incidents resolve in 3–4 tool calls; the ceiling is a safety net, not a typical limit |
| **Reflection cap (max 2 retries)** | Diminishing returns after 2 regeneration attempts. Prevents burning Bedrock quota on marginal quality improvements |
| **Cached context per run** | Feedback hints, learnings, and container hints load once and cache in `_run_cache`. Avoids redundant file reads during regeneration retries |

**Bedrock scaling characteristics:**
- Bedrock auto-scales inference — no provisioned capacity needed for moderate load
- For sustained high throughput, request Provisioned Throughput for Claude models
- Cross-region inference (`global.*` model IDs) distributes load across AWS regions automatically
- Rate limits apply per-account; monitor `ThrottlingException` and implement exponential backoff

### 3. Data Layer

**Assumption:** Pipeline event volume grows linearly with incident count. Each run produces 5–8 events (~2–5 KB each). At 100 incidents/day, that's ~500–800 events/day.

**Current capacity:** PostgreSQL 16 on a single Docker volume. Sufficient for thousands of sessions and tens of thousands of events without optimization.

**Scaling path:**

| Scale | Approach |
|-------|----------|
| **10–100 incidents/day** | Current setup works. Add indexes on `pipeline_events(session_id, stage)` |
| **100–1,000/day** | Move PostgreSQL to RDS. Add read replica for dashboard queries |
| **1,000+/day** | Partition `pipeline_events` by date. Archive old sessions to S3. Move FAISS to pgvector (already in PostgreSQL) |

**JSONL files → database migration path:**
- `feedback_hints.md` → stays as file (SRE-edited, low volume)
- `learnings.jsonl` → PostgreSQL table with indexed `timestamp` and `efficiency_score`
- `ticket_feedback.jsonl` → PostgreSQL table with indexed `ticket_key` (already persisted as pipeline events; file becomes redundant)

### 4. Knowledge Base (RAG)

**Assumption:** The current 7 inline runbooks cover common scenarios. Production deployments need 50–500+ runbooks from wikis, postmortems, and vendor documentation.

| Scale | Vector Store | Rebuild Time | Memory |
|-------|-------------|-------------|--------|
| 7 runbooks (current) | FAISS in-memory | <1s on startup | ~5 MB |
| 50–100 runbooks | FAISS in-memory | ~5s on startup | ~50 MB |
| 500+ runbooks | pgvector / Pinecone | Persistent (no rebuild) | Offloaded to DB |

**Technical decision:** We chose FAISS in-memory because (a) the runbook corpus is small and static, (b) it requires zero infrastructure beyond the Python process, and (c) top-k=3 retrieval over 7 documents is effectively instant. The trade-off is that the index rebuilds on every container restart and isn't shared across instances.

**Migration to pgvector:** Since PostgreSQL is already in the stack, pgvector is the natural next step — same connection, same backups, persistent index, shared across instances.

### 5. Monitored Infrastructure

**Assumption:** The agent monitors the co-located Reaction Commerce stack via Docker socket. In production, the monitored infrastructure would be remote (Kubernetes, ECS, bare metal).

**Scaling the monitoring surface:**
- Replace Docker socket bind-mount with a remote Docker API or Kubernetes API client
- Add service discovery (Consul, K8s service accounts) so the agent knows what to inspect
- Instrument with OpenTelemetry for traces/metrics alongside the agent's log-based analysis
- For multi-cluster setups, deploy one agent instance per cluster (or use a central agent with cluster-scoped credentials)

---

## Assumptions & Trade-offs

| Assumption | Trade-off | Mitigation |
|------------|-----------|------------|
| Single-node deployment is sufficient for hackathon | No HA, no failover | PostgreSQL persists all state; restart recovers cleanly |
| FAISS in-memory is fast enough | Index lost on restart; not shared across instances | Rebuild is <1s for 7 runbooks; migrate to pgvector at scale |
| Filesystem JSONL for feedback | Not shared across instances; no concurrent write safety | Low write volume (1 entry per ticket); migrate to DB for multi-instance |
| Bedrock handles scaling transparently | Rate limits and cold starts possible under burst | Dual-model strategy reduces total calls; add retry with backoff |
| Sequential pipeline (no parallel tool calls) | Missed optimization — logs + stats could fetch simultaneously | LangGraph supports parallel branches; implement when latency becomes critical |
| In-memory incident tracker | Lost on restart; not shared | Acceptable for hackathon; migrate to PostgreSQL for durability |
| 30s Jira polling interval | Wastes API calls when no tickets are active | Switch to Jira webhooks or adaptive polling (back off when idle) |
| Conversation window truncation (12 turns for tickets, 6 for planning) | May lose early context in long investigations | Sufficient for 95%+ of incidents; add summarization for marathon sessions |

---

## Deployment Topology Options

### Option A: Current (Single Node)

```
Docker Compose on one host
├── sre-agent (1 instance)
├── chat-interface (nginx)
├── postgres (local volume)
└── monitored services (api, storefront, mongo, redis, maildev)
```

**Best for:** Development, demos, small teams (1–5 SREs), <50 incidents/day.

### Option B: Separated Concerns

```
ECS / EKS Cluster
├── sre-agent (2–4 tasks, ALB, auto-scaling on CPU)
├── chat-interface (static assets on S3 + CloudFront)
├── RDS PostgreSQL (Multi-AZ)
└── Monitored infrastructure (separate VPC / cluster)
```

**Best for:** Production teams (5–20 SREs), 50–500 incidents/day. Adds HA and separates the agent from the monitored workload.

### Option C: Event-Driven

```
Alert sources (PagerDuty, CloudWatch, Datadog)
  │
  ▼
SQS Queue ──▶ sre-agent (ECS tasks, queue-triggered auto-scaling)
  │
  ▼
PostgreSQL (RDS) + pgvector + S3 (archived events)
  │
  ▼
Jira / Slack / PagerDuty (outbound integrations)
```

**Best for:** Large-scale operations (20+ SREs), 500+ incidents/day. Alert-driven invocation eliminates the chat interface bottleneck for automated triage. Chat UI remains available for interactive investigation.

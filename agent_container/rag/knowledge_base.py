"""
RAG Knowledge Base — SRE Runbooks
Embeds a curated set of SRE runbooks into a FAISS vector store using
Amazon Titan Embeddings (via Bedrock). Retrieval augments the agent's
context at query time without fine-tuning the model.
"""

import os
from langchain_aws import BedrockEmbeddings
from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document
from langchain_core.vectorstores import VectorStoreRetriever

# ---------------------------------------------------------------------------
# Runbook Corpus
# Add / edit documents here to expand the SRE knowledge base.
# ---------------------------------------------------------------------------
RUNBOOKS: list[Document] = [
    Document(
        page_content="""
HIGH CPU USAGE RUNBOOK
Symptoms: CPU usage above 90% for more than 5 minutes; service degradation.

Steps:
1. Identify top processes:   `top -bn1 | head -20` or `ps aux --sort=-%cpu | head`
2. Attach to the container:  `docker stats` for quick per-container view
3. Check for recent deploys — a new code path may be hot-looping
4. Profile if a known service: attach profiler (py-spy, async-profiler) to get flame graph
5. If OOM is imminent, gracefully restart:  `docker restart <service>`
6. Scale horizontally if load is legitimate business traffic
7. Add CPU throttling if a batch job is a noisy neighbour

Escalation: If CPU stays >90% for >30 min or customer SLA is at risk → escalate to P1 and page on-call lead.
""",
        metadata={"source": "high_cpu_runbook", "category": "compute"},
    ),
    Document(
        page_content="""
SERVICE DOWN RUNBOOK
Symptoms: Health check failing, 5xx error rate spike, connection refused.

Steps:
1. Check service logs:  `docker logs <service_name> --tail 100`
2. Verify upstream dependencies (database, cache, third-party APIs) are healthy
3. Review recent deployments or config-map changes in the last 2 hours
4. Restart if crash-looping:  `docker restart <service_name>`
5. Roll back last deploy if root cause is a bad release
6. Update incident status and notify stakeholders immediately

Escalation: ANY customer-facing service outage → create P1 incident immediately and notify on-call lead.
""",
        metadata={"source": "service_down_runbook", "category": "availability"},
    ),
    Document(
        page_content="""
DATABASE CONNECTION ISSUES RUNBOOK
Symptoms: Connection pool exhausted, query timeouts, "too many connections" errors.

Steps (PostgreSQL example):
1. Count active connections:
   SELECT count(*) FROM pg_stat_activity;

2. Find long-running queries:
   SELECT pid, now() - query_start AS duration, query
   FROM pg_stat_activity WHERE state = 'active'
   ORDER BY duration DESC LIMIT 20;

3. Kill a blocking query (use carefully):
   SELECT pg_terminate_backend(<pid>);

4. Check max_connections vs active:
   SHOW max_connections;

5. Review connection pool config (PgBouncer pool_size / RDS max_connections)
6. Restart connection pooler if deadlocked

MongoDB equivalent: use `db.currentOp()` and `db.killOp(<opid>)`.

Mitigation: Restart PgBouncer / RDS Proxy as temporary relief; always file a follow-up ticket.
""",
        metadata={"source": "database_runbook", "category": "database"},
    ),
    Document(
        page_content="""
MEMORY LEAK RUNBOOK
Symptoms: RSS/heap growing unbounded, OOM kills in container events, swap spike.

Steps:
1. Check memory:  `free -h` and `docker stats`
2. Identify leaking process: `ps aux --sort=-%mem | head`
3. Capture heap dump (Node.js):  `kill -USR2 <pid>` → generates heapdump
4. Capture heap dump (Python):   use `tracemalloc` or `memray`
5. Restart process to restore service — this is temporary
6. File a bug with the heap dump for the owning team

Escalation: Multiple pods/instances OOMing simultaneously → escalate to P1; coordinate with platform team for emergency scaling.
""",
        metadata={"source": "memory_leak_runbook", "category": "compute"},
    ),
    Document(
        page_content="""
DISK SPACE RUNBOOK
Symptoms: Disk usage >85%, write failures, log rotation errors, "no space left on device".

Steps:
1. Check usage:    `df -h` and `du -sh /* | sort -rh | head -20`
2. Clean old logs: `find /var/log -name '*.log' -mtime +7 -delete`
3. Clean Docker:   `docker system prune -f`  (removes stopped containers, dangling images, unused networks)
4. Check core dumps: `find / -name 'core*' -size +100M 2>/dev/null`
5. If application data: expand EBS/EFS volume or add a data mount
6. Verify log rotation is configured (`/etc/logrotate.d/`)

Alert thresholds: Warn at 80%, Critical at 90%, Page at 95%.
""",
        metadata={"source": "disk_space_runbook", "category": "storage"},
    ),
    Document(
        page_content="""
NETWORK LATENCY RUNBOOK
Symptoms: High p99 latency, inter-service timeouts, intermittent packet loss.

Steps:
1. Baseline latency:  `ping <host>` and `traceroute <host>`
2. Network interface stats: `ip -s link` — look for RX/TX errors or drops
3. DNS resolution check:  `time dig <hostname>` — slow DNS > 100ms is a red flag
4. Security group / ACL audit — check for recent firewall rule changes
5. Bandwidth test between nodes:  `iperf3 -s` (server), `iperf3 -c <server>` (client)
6. Check for noisy-neighbour on shared hypervisor — migrate if needed

Common culprits: misconfigured MTU (use 1450 for most VPC setups), expired ARP cache, DNS TTL too low.
""",
        metadata={"source": "network_latency_runbook", "category": "network"},
    ),
    Document(
        page_content="""
DEPLOYMENT ROLLBACK RUNBOOK
Symptoms: Error rate spike immediately after a release, new errors in logs correlated with deploy timestamp.

Steps:
1. Confirm deploy time vs incident start time overlap
2. Identify the exact image tag / commit SHA that was deployed
3. Trigger rollback to last known-good image:
   Docker Compose:  edit image tag → `docker compose up -d <service>`
   Kubernetes:      `kubectl rollout undo deployment/<name>`
4. Verify rollback is complete and metrics normalise (allow 5 min)
5. Update incident with root cause: "bad deploy <SHA>"
6. Open post-mortem ticket; block the bad SHA from auto-deploy

Prevention: enforce blue/green or canary deploy strategy; require passing smoke tests before full rollout.
""",
        metadata={"source": "rollback_runbook", "category": "deployment"},
    ),
]


def build_vector_store(region: str, aws_access_key_id: str, aws_secret_access_key: str) -> FAISS:
    """
    Embed all runbook documents with Amazon Titan Text Embeddings and store in FAISS.
    Called once at startup; the resulting index is held in memory.
    """
    embeddings = BedrockEmbeddings(
        model_id="amazon.titan-embed-text-v1",
        region_name=region,
        aws_access_key_id=aws_access_key_id,
        aws_secret_access_key=aws_secret_access_key,
    )
    return FAISS.from_documents(RUNBOOKS, embeddings)


def get_retriever(vector_store: FAISS, k: int = 3) -> VectorStoreRetriever:
    """Return a retriever that surfaces the top-k most relevant runbook chunks."""
    return vector_store.as_retriever(search_kwargs={"k": k})

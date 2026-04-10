"""
SRE Agent — custom LangGraph StateGraph.
Pipeline: classify → [clarify | plan → generate ⇔ tools] → reflect → create_ticket → populate_jira_ticket → evaluate_run
Observability: every node emits structured logs captured by LangSmith.
Feedback loop: evaluate_run self-assesses efficiency; SRE hints + learnings injected into generate.
"""

import logging
import os
import json
import base64
import time
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest
from typing import Annotated, Any, Literal, TypedDict

from langchain_aws import ChatBedrockConverse
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.graph import END, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from pydantic import BaseModel, Field

import jira_utils

from tools.docker_runtime import (
    chaos_restart_container,
    exec_container_command,
    get_container_logs,
    get_container_stats,
    list_runtime_containers,
)
from tools.incidents import (
    create_incident,
    get_incident,
    list_active_incidents,
    update_incident_status,
)

log = logging.getLogger("sre-agent")

# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """You are an SRE (Site Reliability Engineering) Agent.

Your responsibilities:
- Help engineers diagnose, triage, and resolve incidents quickly
- Create and track incidents with accurate severity levels (P1–P4)
- Pull relevant runbooks and procedures from your knowledge base only after you identify
    a specific service, concrete error pattern, or clear symptom cluster.
- Inspect runtime signals from the local container platform (logs, stats, health)
- Provide step-by-step, actionable remediation guidance
- Update incident status as the situation evolves
- Analyse attached images (screenshots, dashboards, graphs, error dialogs) to aid diagnosis
- Read and summarise attached PDF documents (runbooks, postmortems, architecture docs)

Severity guide:
- P1: Complete outage or critical data loss — immediate response required
- P2: Severe degradation, significant customer impact — respond within 15 min
- P3: Partial degradation, workaround available — respond within 1 hour
- P4: Minor issue, no customer impact — respond within 1 business day

When an engineer reports an issue:
1. Acknowledge and ask clarifying questions if severity is unclear
2. Create an incident with the appropriate severity
3. Use the runbook context provided (if any) to guide remediation
4. Update the incident status as steps are completed
5. Suggest escalation when thresholds are breached

Runtime triage rules:
- Prefer evidence-first diagnosis: gather logs + metrics before proposing root cause
- Use container tools to inspect the affected service and direct dependencies
- For chaos drills, only use explicit chaos tools (for example restart) and clearly state impact
- Never claim certainty without supporting evidence from tool output
- IMPORTANT: An empty incident tracker does NOT mean the system is healthy. If a user
  reports a problem, always inspect container logs and metrics regardless of what
  list_active_incidents returns. Absence of tracked incidents is not evidence of health.

Jira integration:
- You do NOT need a Jira tool. A Jira ticket is created AUTOMATICALLY by the pipeline
  after your response — the system extracts a structured ticket from the conversation.
- When a user asks you to "create a Jira ticket", summarize the incident clearly
  (title, severity, steps taken, next actions) so the automatic ticket extraction
  produces a high-quality result. Never say you cannot create Jira tickets.
- If the user asks about existing Jira tickets or wants to update one, acknowledge
  the request and note that Jira operations are handled outside your tool scope,
  but the pipeline will generate/update ticket content automatically.

Be concise, technical, and focused on restoring service. Avoid fluff.
"""

PLAN_PROMPT = """You are a triage planner for an SRE incident response workflow.
Given the latest conversation context, decide whether tools are needed now.

Output structured fields:
- needs_tools: true if the assistant should call tools right now.
- tool_category:
    - "none" when a direct answer/clarification is best and no tool calls are needed now.
    - "discovery" for safe investigation steps (list services, read logs/stats, search runbooks).
    - "remediation" when investigation already points to concrete corrective actions and
        higher-impact tools may be required.
- logic: one concise sentence explaining the decision.

Guardrails:
- Prefer "discovery" before "remediation" unless evidence is already strong.
- Do not use "remediation" for vague user reports.
- If context is incomplete, choose "none" or "discovery", never aggressive actions first.
"""

CLASSIFY_PROMPT = """You are a routing classifier for an SRE incident response agent.
Analyse the user message and choose ONE route:

- "clarify": The message is too vague — affected service, symptoms, or environment are completely
  unknown and a single focused question would meaningfully unblock the investigation.
- "generate": There is enough context to begin investigation, diagnosis, or remediation.
  Use this when ANY of these are true: a service name is mentioned, an error or symptom is
  described, an image/screenshot/log is attached, or metrics are referenced.

Bias strongly toward "generate" — only route to "clarify" when the message is truly too
ambiguous to act on. If an image, screenshot, or PDF is attached, ALWAYS route to "generate".
"""

CLARIFY_SYSTEM_PROMPT = """You are an SRE agent gathering information for incident diagnosis.
Ask exactly ONE focused, specific clarifying question that will most unblock the investigation.
Do not ask multiple questions. Do not guess or speculate. Be concise and professional.
"""

REFLECT_PROMPT = """You are a quality reviewer for an SRE agent response.
Score the response 1–5 strictly on how well it serves an SRE resolving a real incident:

5 – Excellent: evidence-based conclusion, concrete actionable steps, incident ticket created/referenced where warranted
4 – Good: helpful with specific guidance; minor completeness gaps are acceptable — score 4 does NOT trigger regeneration
3 – Needs work: relevant but vague, or drew conclusions without gathering evidence first
2 – Poor: generic, unhelpful, or skipped an obvious investigation step
1 – Bad: wrong, off-topic, or potentially harmful

IMPORTANT: Only scores 1–3 trigger regeneration. Be fair — not every response needs a ticket.
When score ≤ 3, provide a concise critique (1–2 sentences) naming exactly what is missing or wrong.
When score ≥ 4, leave critique empty.
"""

TICKET_PROMPT = """Extract a structured engineering ticket from this SRE conversation.
This ticket goes directly to the development team — be specific and actionable.

Rules:
- Use ONLY information explicitly stated in the conversation. Do not invent details.
- If the conversation is a clarification exchange only (no actual incident reported or
  investigated yet), use severity "N/A" and note that in the summary.
- steps_taken: what was actually done during this conversation (tool calls, findings).
- next_actions: concrete, assigned-team-facing tasks with enough detail to act without
  re-reading the chat.
- assigned_team: the specific service owner, platform team, or on-call rotation responsible.
"""

EVALUATE_PROMPT = """You are an efficiency reviewer for an SRE agent pipeline.
You will be given a summary of the pipeline run: which nodes were traversed, how many
tool calls were made, how many regeneration loops happened, and the final outcome.

Your job is to assess whether the agent could have resolved this faster with better guidance.

Output structured fields:
- efficiency_score: 1–5 (5 = optimal, 1 = severely wasteful)
- bottleneck_node: which pipeline step caused the most overhead ("none" if efficient)
- wasted_steps: list of specific actions that were unnecessary or redundant
- suggested_hint: a ONE-LINE directive an SRE could add to feedback_hints.md so the agent
  handles similar incidents faster next time (empty string if score >= 4)
- time_category: "fast" (< 3 tool calls), "normal" (3–6), "slow" (> 6)
"""

# ---------------------------------------------------------------------------
# Structured output schemas
# ---------------------------------------------------------------------------


class ClassifyOutput(BaseModel):
    route: Literal["clarify", "generate"] = Field(description="Routing decision")
    reason: str = Field(description="One sentence explaining the routing decision")


class ReflectOutput(BaseModel):
    score: int = Field(description="Quality score 1–5", ge=1, le=5)
    critique: str = Field(default="", description="What is missing or wrong (empty if score ≥ 4)")
    issues: list[str] = Field(default_factory=list, description="Specific issues found (empty if score ≥ 4)")


class TicketOutput(BaseModel):
    title: str = Field(description="Short incident title under 80 chars")
    severity: Literal["P1", "P2", "P3", "P4", "N/A"] = Field(description="Incident severity or N/A if no incident yet")
    summary: str = Field(description="2–3 sentence summary of problem and actions taken")
    steps_taken: list[str] = Field(default_factory=list, description="Steps taken during this conversation")
    next_actions: list[str] = Field(default_factory=list, description="Concrete next steps for the dev team")
    assigned_team: str = Field(default="unknown", description="Team or service area responsible")


class PlanOutput(BaseModel):
    needs_tools: bool = Field(description="Whether tools should be used at this step")
    tool_category: Literal["none", "discovery", "remediation"] = Field(
        description="The tool class to allow at this step"
    )
    logic: str = Field(description="One sentence explaining this planning decision")


class EvaluateOutput(BaseModel):
    efficiency_score: int = Field(description="Efficiency score 1–5", ge=1, le=5)
    bottleneck_node: str = Field(default="none", description="Pipeline node that caused most overhead")
    wasted_steps: list[str] = Field(default_factory=list, description="Unnecessary or redundant actions")
    suggested_hint: str = Field(default="", description="One-line directive for feedback_hints.md")
    time_category: Literal["fast", "normal", "slow"] = Field(description="Overall speed classification")


# ---------------------------------------------------------------------------
# Graph state
# ---------------------------------------------------------------------------


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    route: str             # "clarify" | "generate"
    routing_reason: str
    reflection_score: int  # 1–5; 0 = not yet evaluated
    reflection_critique: str
    reflection_count: int  # guard: max 2 regeneration attempts
    plan_needs_tools: bool
    plan_tool_category: str
    plan_logic: str
    ticket: dict           # TicketOutput.model_dump() or {}
    jira_ticket_markdown: str
    jira_issue: dict
    run_metrics: dict      # step counts, tool call counts, timing
    evaluation: dict       # EvaluateOutput from the self-evaluation node

# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

BASE_INCIDENT_TOOLS = [
    create_incident,
    get_incident,
    update_incident_status,
    list_active_incidents,
]

BASE_DISCOVERY_TOOLS = [
    list_runtime_containers,
    get_container_logs,
    get_container_stats,
]

HIGH_IMPACT_RUNTIME_TOOLS = [
    exec_container_command,
    chaos_restart_container,
]


def build_agent_executor(retriever: Any = None):
    """
    Build and return a compiled LangGraph StateGraph.
    Pipeline: classify → [clarify | plan → generate ↔ tools] → reflect → create_ticket → populate_jira_ticket
    """
    model_id = os.environ.get("BEDROCK_MODEL_ID", "anthropic.claude-3-haiku-20240307-v1:0")
    fast_model_id = os.environ.get("BEDROCK_FAST_MODEL_ID", "anthropic.claude-3-haiku-20240307-v1:0")
    region = os.environ.get("AWS_BEDROCK_REGION", "us-west-2")
    aws_key = os.environ.get("AWS_ACCESS_KEY_ID")
    aws_secret = os.environ.get("AWS_SECRET_ACCESS_KEY")

    _common = dict(region_name=region, aws_access_key_id=aws_key, aws_secret_access_key=aws_secret)

    main_kwargs: dict = dict(model=model_id, max_tokens=2048, temperature=0.1, **_common)
    if model_id.startswith("arn:"):
        main_kwargs["provider"] = os.environ.get("BEDROCK_MODEL_PROVIDER", "anthropic")

    main_llm = ChatBedrockConverse(**main_kwargs)
    fast_llm = ChatBedrockConverse(model=fast_model_id, max_tokens=256, temperature=0.0, **_common)

    @tool
    def search_runbooks(query: str, k: int = 3) -> str:
        """Retrieve relevant SRE runbook snippets when a service or error pattern is known."""
        if retriever is None:
            return "Runbook retriever is unavailable in this environment."
        try:
            docs = retriever.invoke(query)
        except Exception as exc:
            return f"Runbook retrieval failed: {exc}"

        if not docs:
            return "No matching runbooks found."

        selected = docs[: max(1, min(k, len(docs)))]
        parts = []
        for i, doc in enumerate(selected, start=1):
            source = (doc.metadata or {}).get("source", "unknown")
            snippet = " ".join(str(doc.page_content).strip().split())[:900]
            parts.append(f"[{i}] source={source}\n{snippet}")
        return "\n\n---\n\n".join(parts)

    discovery_tools = [*BASE_INCIDENT_TOOLS, *BASE_DISCOVERY_TOOLS, search_runbooks]
    all_tools = [*discovery_tools, *HIGH_IMPACT_RUNTIME_TOOLS]

    classify_llm  = fast_llm.with_structured_output(ClassifyOutput)
    plan_llm      = main_llm.with_structured_output(PlanOutput)
    reflect_llm   = main_llm.with_structured_output(ReflectOutput)
    ticket_llm    = main_llm.with_structured_output(TicketOutput)
    evaluate_llm  = fast_llm.with_structured_output(EvaluateOutput)
    tool_executor = ToolNode(all_tools)

    # ── Feedback hints & learnings (SRE-driven improvement loop) ─────────
    hints_path = Path(__file__).with_name("feedback_hints.md")
    learnings_path = Path(__file__).with_name("learnings.jsonl")
    ticket_feedback_path = Path(__file__).with_name("ticket_feedback.jsonl")

    def _load_feedback_hints() -> str:
        """Read the SRE-authored feedback_hints.md file (may be empty)."""
        try:
            if hints_path.exists():
                text = hints_path.read_text(encoding="utf-8").strip()
                if text:
                    return text
        except Exception as exc:
            log.warning("[feedback] failed to read hints (%s)", exc)
        return ""

    def _load_recent_learnings(n: int = 5) -> list[dict]:
        """Load the last N run evaluations from learnings.jsonl."""
        try:
            if not learnings_path.exists():
                return []
            lines = learnings_path.read_text(encoding="utf-8").strip().splitlines()
            recent = lines[-n:] if len(lines) > n else lines
            parsed = []
            for line in recent:
                line = line.strip()
                if line:
                    parsed.append(json.loads(line))
            return parsed
        except Exception as exc:
            log.warning("[feedback] failed to read learnings (%s)", exc)
            return []

    def _append_learning(entry: dict) -> None:
        """Append one evaluation entry to learnings.jsonl."""
        try:
            with open(learnings_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, default=str) + "\n")
        except Exception as exc:
            log.warning("[feedback] failed to write learning (%s)", exc)

    def _load_ticket_feedback(n: int = 10) -> list[dict]:
        """Load the most recent N SRE ticket feedback entries."""
        try:
            if not ticket_feedback_path.exists():
                return []
            lines = ticket_feedback_path.read_text(encoding="utf-8").strip().splitlines()
            recent = lines[-n:] if len(lines) > n else lines
            parsed = []
            for line in recent:
                line = line.strip()
                if line:
                    parsed.append(json.loads(line))
            return parsed
        except Exception as exc:
            log.warning("[feedback] failed to read ticket feedback (%s)", exc)
            return []

    # ── Run metrics tracker ──────────────────────────────────────────────
    _node_timings: dict[str, float] = {}
    _node_call_counts: dict[str, int] = {}
    _run_cache: dict = {}           # cleared per-run; caches hints/learnings/container_hint
    MAX_TOOL_ITERATIONS = 6         # hard ceiling on tool-call loops per run

    def _track_node(name: str, fn):
        """Wrap a node function to record wall-clock time and call count."""
        def wrapper(state: AgentState) -> dict:
            _node_call_counts[name] = _node_call_counts.get(name, 0) + 1
            t0 = time.time()
            result = fn(state)
            elapsed = time.time() - t0
            _node_timings[name] = _node_timings.get(name, 0.0) + elapsed
            return result
        return wrapper

    def _build_run_metrics(state: AgentState) -> dict:
        """Compile run metrics from tracked node timings and message history."""
        from langchain_core.messages import ToolMessage

        tool_call_count = 0
        llm_response_count = 0
        # Per-tool breakdown: {tool_name: {"count": N, "calls": [{input, output}]}}
        tools_used: dict[str, dict] = {}
        # Track pending tool calls by ID so we can pair with ToolMessage results
        pending_tc: dict[str, dict] = {}

        for m in state["messages"]:
            if isinstance(m, AIMessage):
                tcs = getattr(m, "tool_calls", None) or []
                if tcs:
                    tool_call_count += len(tcs)
                    for tc in tcs:
                        if isinstance(tc, dict):
                            name = tc.get("name", "unknown")
                            tc_id = tc.get("id", "")
                            args = tc.get("args", {})
                            if name not in tools_used:
                                tools_used[name] = {"count": 0, "calls": []}
                            tools_used[name]["count"] += 1
                            entry = {"input": args}
                            tools_used[name]["calls"].append(entry)
                            if tc_id:
                                pending_tc[tc_id] = entry
                else:
                    llm_response_count += 1
            elif isinstance(m, ToolMessage):
                tc_id = getattr(m, "tool_call_id", None)
                if tc_id and tc_id in pending_tc:
                    pending_tc[tc_id]["output"] = str(m.content)[:500]

        # Build a compact summary: [{name, count, inputs_preview}]
        tools_summary = []
        for name, info in tools_used.items():
            tools_summary.append({
                "name": name,
                "count": info["count"],
                "calls": [
                    {
                        "input": {k: (str(v)[:200] if isinstance(v, str) else v) for k, v in (c.get("input") or {}).items()},
                        "output": (c.get("output") or "")[:300],
                    }
                    for c in info["calls"]
                ],
            })

        total_time = sum(_node_timings.values())
        return {
            "total_time_sec": round(total_time, 2),
            "node_timings": {k: round(v, 2) for k, v in _node_timings.items()},
            "node_call_counts": dict(_node_call_counts),
            "tool_call_count": tool_call_count,
            "llm_response_count": llm_response_count,
            "regeneration_count": state.get("reflection_count", 0),
            "total_nodes_traversed": sum(_node_call_counts.values()),
            "tools_used": tools_summary,
        }

    template_path = Path(__file__).with_name("template.md")
    fallback_template = """h1. {{title}}

h2. Priority
{{severity}}

h2. Assigned Team
{{assigned_team}}

h2. Incident Summary
{{summary}}

h2. Steps Taken
{{steps_taken}}

h2. Next Actions
{{next_actions}}
"""

    def _load_jira_template() -> str:
        try:
            if template_path.exists():
                return template_path.read_text(encoding="utf-8")
        except Exception as exc:
            log.warning("[jira] failed to load template (%s), using fallback", exc)
        return fallback_template

    jira_template = _load_jira_template()

    def _format_list(items: Any) -> str:
        if not isinstance(items, list) or not items:
            return "- None"
        formatted: list[str] = []
        for item in items:
            text = str(item).strip()
            if text:
                formatted.append(f"* {text}")
        return "\n".join(formatted) if formatted else "- None"

    def _render_jira_ticket_template(state: AgentState, ticket: dict) -> str:
        values = {
            "title": str(ticket.get("title") or "No ticket title generated"),
            "severity": str(ticket.get("severity") or "N/A"),
            "assigned_team": str(ticket.get("assigned_team") or "unknown"),
            "summary": str(ticket.get("summary") or "No summary generated."),
            "steps_taken": _format_list(ticket.get("steps_taken")),
            "next_actions": _format_list(ticket.get("next_actions")),
        }

        rendered = jira_template
        for key, value in values.items():
            rendered = rendered.replace(f"{{{{{key}}}}}", value)
        return rendered

    def _get_env(name: str) -> str:
        return str(os.environ.get(name, "")).strip().strip('"').strip("'")

    def _create_jira_issue_from_markdown(ticket: dict, markdown: str) -> dict:
        return jira_utils.create_jira_issue(
            summary=str(ticket.get("title") or "SRE Incident Follow-up"),
            description=markdown,
            severity=str(ticket.get("severity") or "N/A"),
        )

    def _has_tool_call(state: AgentState, tool_name: str) -> bool:
        for m in state["messages"]:
            if isinstance(m, AIMessage):
                for tc in getattr(m, "tool_calls", []) or []:
                    if isinstance(tc, dict) and tc.get("name") == tool_name:
                        return True
        return False

    # ── Node: classify ───────────────────────────────────────────────────────
    def node_classify(state: AgentState) -> dict:
        """Fast routing: does the message have enough context to act (generate)
        or do we need one clarifying question first (clarify)?"""
        last_human = next(
            (m for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), None
        )
        if last_human is None:
            return {"route": "generate", "routing_reason": "no user message found"}

        content = last_human.content
        # Any image block → always generate (visual context is enough to start)
        if isinstance(content, list):
            if any(isinstance(b, dict) and b.get("type") == "image_url" for b in content):
                return {"route": "generate", "routing_reason": "image/visual content attached"}
            text = " ".join(b.get("text", "") for b in content if isinstance(b, dict))
        else:
            text = str(content)

        try:
            convo_tail = list(state["messages"][-3:])
            # Bedrock requires conversation to end with a user message.
            if convo_tail and isinstance(convo_tail[-1], AIMessage):
                convo_tail.append(HumanMessage(content="Please classify the conversation above."))
            result: ClassifyOutput = classify_llm.invoke([
                SystemMessage(content=CLASSIFY_PROMPT),
                *convo_tail,
            ])
            log.info("[classify] route=%s | %s", result.route, result.reason)
            return {"route": result.route, "routing_reason": result.reason}
        except Exception as exc:
            log.warning("[classify] failed (%s), defaulting to generate", exc)
            return {"route": "generate", "routing_reason": "classification error — defaulting to generate"}

    # ── Node: plan ───────────────────────────────────────────────────────────
    def node_plan(state: AgentState) -> dict:
        """Decide whether tools are needed now and which category is appropriate."""
        tail = list(state["messages"][-6:])
        # Bedrock requires conversation to end with a user message.
        if tail and isinstance(tail[-1], AIMessage):
            tail.append(HumanMessage(content="Based on the conversation above, decide the next step."))
        try:
            result: PlanOutput = plan_llm.invoke([
                SystemMessage(content=PLAN_PROMPT),
                *tail,
            ])
            log.info(
                "[plan] needs_tools=%s category=%s logic=%s",
                result.needs_tools,
                result.tool_category,
                result.logic,
            )
            return {
                "plan_needs_tools": result.needs_tools,
                "plan_tool_category": result.tool_category,
                "plan_logic": result.logic,
            }
        except Exception as exc:
            log.warning("[plan] failed (%s), defaulting to discovery", exc)
            return {
                "plan_needs_tools": True,
                "plan_tool_category": "discovery",
                "plan_logic": "planning error - defaulting to discovery",
            }

    # ── Node: clarify ────────────────────────────────────────────────────────
    def node_clarify(state: AgentState) -> dict:
        """Ask a single targeted clarifying question; bypasses ticket creation."""
        msgs = [SystemMessage(content=CLARIFY_SYSTEM_PROMPT)] + list(state["messages"])
        response = main_llm.invoke(msgs)
        log.info("[clarify] generated clarifying question")
        return {"messages": [response], "ticket": {}, "jira_ticket_markdown": "", "jira_issue": {}}

    # ── Node: generate ───────────────────────────────────────────────────────
    def node_generate(state: AgentState) -> dict:
        """ReAct step: call LLM with tools bound.
        On regeneration (after low reflect score) appends the critique as context.
        Injects SRE feedback hints and recent learnings for continuous improvement."""
        is_retry = state.get("reflection_count", 0) > 0

        # Clear per-run cache on the first call of a new run
        if not is_retry:
            _run_cache.clear()

        incident_already_created = any(
            getattr(m, "tool_calls", None)
            and any(tc.get("name") == "create_incident" for tc in (m.tool_calls or []))
            for m in state["messages"] if isinstance(m, AIMessage)
        )
        dynamic_system = [SYSTEM_PROMPT]
        if incident_already_created:
            dynamic_system.append(
                "Incident has already been created in this session. Do not create a duplicate incident unless explicitly requested. Focus on diagnosis, validation, and updates."
            )
        dynamic_system.append(
            f"Planner decision: needs_tools={state.get('plan_needs_tools', True)} category={state.get('plan_tool_category', 'discovery')} rationale={state.get('plan_logic', '')}"
        )

        # Load hints/learnings once per run; reuse cached values on retries
        if not is_retry:
            _run_cache["hints"] = _load_feedback_hints()
            raw_learnings = _load_recent_learnings(5)
            _run_cache["learnings"] = [
                l.get("suggested_hint", "")
                for l in raw_learnings
                if l.get("suggested_hint")
            ]
            raw_ticket_fb = _load_ticket_feedback(10)
            _run_cache["ticket_feedback"] = [
                f"[{fb.get('ticket_key', '?')}] rating={fb.get('rating', '?')}/5: {fb.get('comment', '')}"
                for fb in raw_ticket_fb
                if fb.get("comment")
            ]
        hints = _run_cache.get("hints", "")
        if hints:
            dynamic_system.append(
                f"[SRE Feedback Hints — follow these directives to resolve incidents faster]:\n{hints}"
            )
        hints_from_learnings = _run_cache.get("learnings", [])
        if hints_from_learnings:
            dynamic_system.append(
                "[Lessons from recent runs — avoid repeating these inefficiencies]:\n"
                + "\n".join(f"- {h}" for h in hints_from_learnings)
            )
        ticket_fb = _run_cache.get("ticket_feedback", [])
        if ticket_fb:
            dynamic_system.append(
                "[SRE ticket feedback — past resolution quality reviews. Adapt your approach based on this feedback]:\n"
                + "\n".join(f"- {fb}" for fb in ticket_fb)
            )

        msgs: list[BaseMessage] = [SystemMessage(content="\n\n".join(dynamic_system))] + list(state["messages"])

        critique = state.get("reflection_critique", "")
        if is_retry:
            # Bedrock Converse requires the conversation to end with a user message.
            # On retry the last message is the AIMessage from the previous generate,
            # so we must append a HumanMessage (not SystemMessage) to satisfy the API.
            retry_text = "Please regenerate your response."
            if critique:
                retry_text = f"[Self-review feedback — address these issues in your response]: {critique}"
            msgs.append(HumanMessage(content=retry_text))

        # On retries the agent already has all tool data — skip tool calls
        if is_retry:
            tool_category = "none"
            needs_tools = False
        else:
            tool_category = state.get("plan_tool_category", "discovery")
            needs_tools = state.get("plan_needs_tools", True)

        # Enforce tool-call ceiling: if we've already made enough tool calls,
        # force a text synthesis response instead of more tool calls.
        existing_tool_calls = sum(
            len(getattr(m, "tool_calls", []) or [])
            for m in state["messages"] if isinstance(m, AIMessage)
        )
        if existing_tool_calls >= MAX_TOOL_ITERATIONS:
            needs_tools = False
            tool_category = "none"
            log.info(
                "[generate] tool-call ceiling reached (%d/%d), switching to text synthesis",
                existing_tool_calls,
                MAX_TOOL_ITERATIONS,
            )

        if not needs_tools or tool_category == "none":
            response = main_llm.invoke(msgs)
        else:
            # Cache container_hint scan (HumanMessages don't change across retries)
            if "container_hint" not in _run_cache:
                _run_cache["container_hint"] = any(
                    any(token in str(m.content).lower() for token in ["container", "pod", "service", "api-"])
                    for m in state["messages"] if isinstance(m, HumanMessage)
                )
            allowed_tools = discovery_tools
            if tool_category == "remediation" and _run_cache["container_hint"]:
                allowed_tools = all_tools

            response = main_llm.bind_tools(allowed_tools).invoke(msgs)

        log.info(
            "[generate] category=%s needs_tools=%s tool_calls=%d content_len=%d",
            tool_category,
            needs_tools,
            len(getattr(response, "tool_calls", []) or []),
            len(str(response.content)),
        )
        return {"messages": [response]}

    # ── Node: reflect ────────────────────────────────────────────────────────
    def node_reflect(state: AgentState) -> dict:
        """Score the last text response 1–5. Score < 4 triggers one more generation."""
        last_ai = next(
            (
                m for m in reversed(state["messages"])
                if isinstance(m, AIMessage) and not (getattr(m, "tool_calls", None) or [])
            ),
            None,
        )
        if last_ai is None:
            log.info("[reflect] no AI text response found, auto-accepting")
            return {
                "reflection_score": 5,
                "reflection_critique": "",
                "reflection_count": state.get("reflection_count", 0) + 1,
            }

        resp_text = (
            last_ai.content if isinstance(last_ai.content, str)
            else "\n".join(
                b.get("text", "") for b in last_ai.content
                if isinstance(b, dict) and b.get("type") == "text"
            )
        )
        original_ask = next(
            (m.content for m in state["messages"] if isinstance(m, HumanMessage)), ""
        )
        if isinstance(original_ask, list):
            original_ask = " ".join(b.get("text", "") for b in original_ask if isinstance(b, dict))

        try:
            result: ReflectOutput = reflect_llm.invoke([
                SystemMessage(content=REFLECT_PROMPT),
                HumanMessage(
                    content=(
                        f"Original request:\n{str(original_ask)[:600]}\n\n"
                        f"Agent response:\n{resp_text[:1200]}"
                    )
                ),
            ])
            log.info("[reflect] score=%d critique='%s'", result.score, result.critique[:80])
            return {
                "reflection_score": result.score,
                "reflection_critique": result.critique,
                "reflection_count": state.get("reflection_count", 0) + 1,
            }
        except Exception as exc:
            log.warning("[reflect] failed (%s), auto-accepting response", exc)
            return {
                "reflection_score": 5,
                "reflection_critique": "",
                "reflection_count": state.get("reflection_count", 0) + 1,
            }

    # ── Node: create_ticket ──────────────────────────────────────────────────
    def node_create_ticket(state: AgentState) -> dict:
        """Produce a structured dev-team ticket from the full conversation."""
        lines = []
        for m in state["messages"]:
            if isinstance(m, HumanMessage):
                text = (
                    m.content if isinstance(m.content, str)
                    else " ".join(b.get("text", "") for b in m.content if isinstance(b, dict))
                )
                lines.append(f"User: {text[:600]}")
            elif isinstance(m, AIMessage) and not (getattr(m, "tool_calls", None) or []):
                text = (
                    m.content if isinstance(m.content, str)
                    else " ".join(
                        b.get("text", "") for b in m.content
                        if isinstance(b, dict) and b.get("type") == "text"
                    )
                )
                lines.append(f"Agent: {text[:600]}")

        convo_text = "\n".join(lines[-12:])  # last 12 turns keeps token budget tight

        # Inject SRE feedback so ticket quality improves over time
        ticket_system = TICKET_PROMPT
        raw_ticket_fb = _load_ticket_feedback(10)
        fb_lines = [
            f"- [{fb.get('ticket_key', '?')}] rating={fb.get('rating', '?')}/5: {fb.get('comment', '')}"
            for fb in raw_ticket_fb
            if fb.get("comment")
        ]
        if fb_lines:
            ticket_system += (
                "\n\n[SRE feedback on past tickets — adapt your output based on this feedback]:\n"
                + "\n".join(fb_lines)
            )

        try:
            ticket: TicketOutput = ticket_llm.invoke([
                SystemMessage(content=ticket_system),
                HumanMessage(content=f"Conversation:\n{convo_text}"),
            ])
            log.info("[ticket] %s [%s]", ticket.title, ticket.severity)
            return {"ticket": ticket.model_dump()}
        except Exception as exc:
            log.warning("[ticket] structured output failed (%s)", exc)
            return {"ticket": {}}

    # ── Node: populate_jira_ticket ──────────────────────────────────────────
    def node_populate_jira_ticket(state: AgentState) -> dict:
        """Populate a Jira-ready Markdown template from triage + ticket outputs."""
        ticket = state.get("ticket") or {}
        if not ticket:
            log.info("[jira] no ticket generated, skipping template population")
            return {"jira_ticket_markdown": "", "jira_issue": {}}

        jira_markdown = _render_jira_ticket_template(state, ticket)
        log.info(
            "[jira] populated jira markdown (%d chars) — awaiting user submission",
            len(jira_markdown),
        )
        # Do NOT auto-create the Jira issue here.
        # The user triggers creation via the UI button → POST /jira/create-from-message.
        return {"jira_ticket_markdown": jira_markdown, "jira_issue": {}}

    # ── Node: evaluate_run ──────────────────────────────────────────────────
    def node_evaluate_run(state: AgentState) -> dict:
        """Self-evaluate the pipeline run: was it efficient? What could be faster?
        Writes the evaluation to learnings.jsonl so future runs improve."""
        metrics = _build_run_metrics(state)
        ticket = state.get("ticket") or {}

        # Build a summary of what happened for the evaluation LLM
        nodes_visited = ", ".join(
            f"{k}(x{v})" for k, v in metrics.get("node_call_counts", {}).items()
        )
        run_summary = (
            f"Pipeline run summary:\n"
            f"- Nodes visited: {nodes_visited}\n"
            f"- Total nodes traversed: {metrics.get('total_nodes_traversed', 0)}\n"
            f"- Tool calls made: {metrics.get('tool_call_count', 0)}\n"
            f"- LLM responses: {metrics.get('llm_response_count', 0)}\n"
            f"- Regeneration loops: {metrics.get('regeneration_count', 0)}\n"
            f"- Total wall-clock time: {metrics.get('total_time_sec', 0)}s\n"
            f"- Reflection score: {state.get('reflection_score', 0)}\n"
            f"- Route: {state.get('route', '')}\n"
            f"- Ticket severity: {ticket.get('severity', 'N/A')}\n"
            f"- Ticket title: {ticket.get('title', 'none')}\n"
        )

        # Include SRE feedback so suggested_hint addresses real user concerns
        raw_ticket_fb = _load_ticket_feedback(10)
        fb_lines = [
            f"- [{fb.get('ticket_key', '?')}] rating={fb.get('rating', '?')}/5: {fb.get('comment', '')}"
            for fb in raw_ticket_fb
            if fb.get("comment")
        ]
        if fb_lines:
            run_summary += (
                "\nRecent SRE feedback on past runs:\n"
                + "\n".join(fb_lines) + "\n"
            )

        try:
            result: EvaluateOutput = evaluate_llm.invoke([
                SystemMessage(content=EVALUATE_PROMPT),
                HumanMessage(content=run_summary),
            ])
            evaluation = result.model_dump()
            log.info(
                "[evaluate] efficiency=%d bottleneck=%s hint='%s'",
                result.efficiency_score,
                result.bottleneck_node,
                result.suggested_hint[:80],
            )
        except Exception as exc:
            log.warning("[evaluate] failed (%s), recording metrics only", exc)
            evaluation = {
                "efficiency_score": 0,
                "bottleneck_node": "unknown",
                "wasted_steps": [],
                "suggested_hint": "",
                "time_category": "normal",
            }

        # Write to learnings.jsonl for future context injection
        learning_entry = {
            "ticket_title": ticket.get("title", ""),
            "severity": ticket.get("severity", "N/A"),
            "route": state.get("route", ""),
            "metrics": metrics,
            "evaluation": evaluation,
        }
        _append_learning(learning_entry)

        return {"run_metrics": metrics, "evaluation": evaluation}

    # ── Routing functions ────────────────────────────────────────────────────

    def route_after_classify(state: AgentState) -> Literal["clarify", "plan"]:
        route = state.get("route", "generate")
        return "clarify" if route == "clarify" else "plan"

    def route_after_plan(state: AgentState) -> Literal["generate"]:
        return "generate"

    def route_after_generate(state: AgentState) -> Literal["tools", "reflect"]:
        last = state["messages"][-1]
        # Ceiling enforcement is now handled in node_generate (forces text synthesis).
        # Here we only route based on whether the LLM requested tool calls.
        if getattr(last, "tool_calls", None):  # empty list [] is falsy
            return "tools"
        return "reflect"

    def route_after_reflect(state: AgentState) -> Literal["generate", "create_ticket"]:
        score = state.get("reflection_score", 5)
        count = state.get("reflection_count", 0)
        if score < 4 and count < 2:
            log.info("[reflect] score=%d < 4, triggering regeneration (attempt %d)", score, count)
            return "generate"
        return "create_ticket"

    def route_after_create_ticket(state: AgentState) -> Literal["populate_jira_ticket"]:
        return "populate_jira_ticket"

    # ── Graph wiring ─────────────────────────────────────────────────────────

    graph = StateGraph(AgentState)
    graph.add_node("classify",      _track_node("classify", node_classify))
    graph.add_node("clarify",       _track_node("clarify", node_clarify))
    graph.add_node("plan",          _track_node("plan", node_plan))
    graph.add_node("generate",      _track_node("generate", node_generate))
    graph.add_node("tools",         tool_executor)
    graph.add_node("reflect",       _track_node("reflect", node_reflect))
    graph.add_node("create_ticket", _track_node("create_ticket", node_create_ticket))
    graph.add_node("populate_jira_ticket", _track_node("populate_jira_ticket", node_populate_jira_ticket))
    graph.add_node("evaluate_run",  node_evaluate_run)

    graph.set_entry_point("classify")
    graph.add_conditional_edges("classify", route_after_classify,
                                {"clarify": "clarify", "plan": "plan"})
    graph.add_edge("clarify", END)
    graph.add_conditional_edges("plan", route_after_plan,
                                {"generate": "generate"})
    graph.add_conditional_edges("generate", route_after_generate,
                                {"tools": "tools", "reflect": "reflect"})
    graph.add_edge("tools", "generate")
    graph.add_conditional_edges("reflect", route_after_reflect,
                                {"generate": "generate", "create_ticket": "create_ticket"})
    graph.add_conditional_edges("create_ticket", route_after_create_ticket,
                                {"populate_jira_ticket": "populate_jira_ticket"})
    graph.add_edge("populate_jira_ticket", "evaluate_run")
    graph.add_edge("evaluate_run", END)

    return graph.compile()

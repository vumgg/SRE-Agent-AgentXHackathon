"""
SRE Agent — core agent definition.
Uses LangChain's tool-calling agent with ChatBedrockConverse.
RAG context is injected into each user message before the agent runs.
"""

import os
from langchain_aws import ChatBedrockConverse
from langgraph.prebuilt import create_react_agent

from tools.incidents import (
    create_incident,
    get_incident,
    update_incident_status,
    list_active_incidents,
)

SYSTEM_PROMPT = """You are an SRE (Site Reliability Engineering) Agent.

Your responsibilities:
- Help engineers diagnose, triage, and resolve incidents quickly
- Create and track incidents with accurate severity levels (P1–P4)
- Pull relevant runbooks and procedures from your knowledge base
- Provide step-by-step, actionable remediation guidance
- Update incident status as the situation evolves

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

Be concise, technical, and focused on restoring service. Avoid fluff.
"""

# All tools available to the agent
SRE_TOOLS = [
    create_incident,
    get_incident,
    update_incident_status,
    list_active_incidents,
]


def build_agent_executor():
    """
    Instantiate the LangGraph react agent backed by AWS Bedrock.
    Primary model is set via BEDROCK_MODEL_ID env var; falls back to Haiku.
    Returns a LangGraph CompiledGraph (drop-in for AgentExecutor.invoke).
    """
    model_id = os.environ.get(
        "BEDROCK_MODEL_ID", "anthropic.claude-3-haiku-20240307-v1:0"
    )
    region = os.environ.get("AWS_BEDROCK_REGION", "us-west-2")
    aws_key = os.environ.get("AWS_ACCESS_KEY_ID")
    aws_secret = os.environ.get("AWS_SECRET_ACCESS_KEY")

    llm = ChatBedrockConverse(
        model=model_id,
        region_name=region,
        aws_access_key_id=aws_key,
        aws_secret_access_key=aws_secret,
        max_tokens=2048,
        temperature=0.1,
    )

    # create_react_agent accepts the system prompt directly
    return create_react_agent(
        model=llm,
        tools=SRE_TOOLS,
        prompt=SYSTEM_PROMPT,
    )

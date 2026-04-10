"""
SRE Incident Management Tools
These are registered as LangChain @tool callables for the SRE Agent.
"""

import uuid
from datetime import datetime, timezone
from langchain_core.tools import tool

# In-memory incident store — swap for Redis/DB in production
_incidents: dict = {}


@tool
def create_incident(title: str, severity: str, description: str) -> str:
    """
    Create a new SRE incident and return its ID.

    Args:
        title: Short title describing the incident (e.g., "API latency spike")
        severity: Severity level — one of P1 (critical), P2 (high), P3 (medium), P4 (low)
        description: Detailed description of what is happening and initial observations
    """
    incident_id = f"INC-{uuid.uuid4().hex[:8].upper()}"
    _incidents[incident_id] = {
        "id": incident_id,
        "title": title,
        "severity": severity,
        "description": description,
        "status": "open",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updates": [],
    }
    return f"Incident created — ID: {incident_id} | [{severity}] {title} | Status: open"


@tool
def get_incident(incident_id: str) -> str:
    """
    Retrieve full details of an incident by its ID.

    Args:
        incident_id: The incident ID to look up (e.g., INC-AB12CD34)
    """
    incident = _incidents.get(incident_id)
    if not incident:
        return f"Incident {incident_id} not found."

    updates_text = ""
    if incident["updates"]:
        updates_text = "\nUpdates:\n" + "\n".join(
            f"  [{u['timestamp']}] ({u['status']}) {u['note']}"
            for u in incident["updates"]
        )

    return (
        f"ID: {incident['id']}\n"
        f"Title: {incident['title']}\n"
        f"Severity: {incident['severity']}\n"
        f"Status: {incident['status']}\n"
        f"Created: {incident['created_at']}\n"
        f"Description: {incident['description']}"
        f"{updates_text}"
    )


@tool
def update_incident_status(incident_id: str, status: str, note: str) -> str:
    """
    Update the status of an existing incident and add a timestamped note.

    Args:
        incident_id: The incident ID to update
        status: New status — one of: open, investigating, mitigated, resolved
        note: Update note explaining what action was taken or what changed
    """
    incident = _incidents.get(incident_id)
    if not incident:
        return f"Incident {incident_id} not found."

    old_status = incident["status"]
    incident["status"] = status
    incident["updates"].append(
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": status,
            "note": note,
        }
    )
    return (
        f"Incident {incident_id} updated: {old_status} → {status}\n"
        f"Note: {note}"
    )


@tool
def list_active_incidents() -> str:
    """
    List all incidents that are not yet resolved (status: open, investigating, mitigated).
    Returns a summary of each active incident.
    """
    active = [
        f"  {inc['id']} [{inc['severity']}] {inc['title']} — {inc['status']}"
        for inc in _incidents.values()
        if inc["status"] != "resolved"
    ]
    if not active:
        return (
            "No incidents are currently tracked in the incident store. "
            "This does NOT mean the system is healthy — the tracker only reflects "
            "incidents that have been explicitly created. "
            "If a user has reported an issue, continue investigating: "
            "inspect container logs, metrics, and runtime health before drawing any conclusion."
        )
    return f"Active incidents ({len(active)}):\n" + "\n".join(active)

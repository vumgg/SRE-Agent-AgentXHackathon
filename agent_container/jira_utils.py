"""Shared Jira REST API helpers used by both the agent pipeline and manual endpoints."""

import os
import json
import base64
from urllib import error as urlerror
from urllib import request as urlrequest


def _get_env(name: str) -> str:
    return str(os.environ.get(name, "")).strip().strip('"').strip("'")


def get_ticket_status(key: str) -> dict:
    """Fetch the current status of a Jira issue.

    Returns:
      { "key": "DP-12", "status": "In Progress", "resolved": False }
      or { "error": "..." } on failure.
    """
    jira_url = _get_env("JIRA_URL")
    jira_email = _get_env("JIRA_EMAIL")
    jira_api_token = _get_env("JIRA_API_TOKEN")

    if not all([jira_url, jira_email, jira_api_token]):
        return {"error": "Missing Jira environment variables"}

    base_url = jira_url.rstrip("/")
    endpoint = f"{base_url}/rest/api/2/issue/{key}?fields=status,summary"
    token = base64.b64encode(
        f"{jira_email}:{jira_api_token}".encode("utf-8")
    ).decode("ascii")

    req = urlrequest.Request(
        endpoint,
        headers={
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
        },
    )
    try:
        with urlrequest.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            status_name = (
                body.get("fields", {})
                    .get("status", {})
                    .get("name", "Unknown")
            )
            status_category = (
                body.get("fields", {})
                    .get("status", {})
                    .get("statusCategory", {})
                    .get("key", "")
            )
            # statusCategory key is "done" for resolved/closed/done states
            resolved = status_category == "done"
            return {"key": key, "status": status_name, "resolved": resolved}
    except urlerror.HTTPError as exc:
        return {"error": f"Jira HTTP {exc.code}", "key": key}
    except Exception as exc:
        return {"error": str(exc), "key": key}


def create_jira_issue(summary: str, description: str, severity: str = "N/A") -> dict:
    """Create a Jira issue via REST API v2.

    Returns a dict with keys:
      status   : "created" | "skipped" | "failed"
      key      : Jira issue key (e.g. DP-12)  — on success
      url      : browse URL                    — on success
      reason   : error message                 — on failure/skip
    """
    jira_url = _get_env("JIRA_URL")
    jira_email = _get_env("JIRA_EMAIL")
    jira_api_token = _get_env("JIRA_API_TOKEN")
    jira_project_key = _get_env("JIRA_PROJECT_KEY")

    if not all([jira_url, jira_email, jira_api_token, jira_project_key]):
        return {"status": "skipped", "reason": "Missing Jira environment variables"}

    base_url = jira_url.rstrip("/")
    endpoint = f"{base_url}/rest/api/2/issue"
    issue_type = _get_env("JIRA_ISSUE_TYPE") or "Task"
    safe_sev = severity.lower().replace("/", "-")

    payload = {
        "fields": {
            "project": {"key": jira_project_key},
            "summary": summary[:255],
            "description": description,
            "issuetype": {"name": issue_type},
            "labels": ["sre-agent", f"severity-{safe_sev}"],
        }
    }

    token = base64.b64encode(
        f"{jira_email}:{jira_api_token}".encode("utf-8")
    ).decode("ascii")

    req = urlrequest.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )

    try:
        with urlrequest.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            issue_key = str(body.get("key") or "")
            issue_id = str(body.get("id") or "")
            browse_url = f"{base_url}/browse/{issue_key}" if issue_key else ""
            return {"status": "created", "id": issue_id, "key": issue_key, "url": browse_url}
    except urlerror.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8")[:500]
        except Exception:
            detail = ""
        return {"status": "failed", "reason": f"Jira HTTP {exc.code}", "detail": detail}
    except Exception as exc:
        return {"status": "failed", "reason": str(exc)}

"""
Docker runtime triage tools.

These tools let the SRE agent inspect and triage local containers as if they
were remote hosts (EC2 instances) behind an abstraction layer.
"""

import os
from datetime import datetime, timedelta, timezone
from typing import Any

import docker
from docker.errors import APIError, NotFound
from langchain_core.tools import tool


def _docker_client() -> docker.DockerClient:
    host = os.getenv("DOCKER_HOST")
    if host:
        return docker.DockerClient(base_url=host)
    return docker.from_env()


def _find_container(container: str):
    client = _docker_client()

    # Direct lookup first (container ID or exact name)
    try:
        return client.containers.get(container)
    except NotFound:
        pass

    # Fallback: partial-name match for convenience in triage
    matches = []
    for c in client.containers.list(all=True):
        names = [n.lstrip("/") for n in c.attrs.get("Name", "").split() if n]
        labels = c.attrs.get("Config", {}).get("Labels", {})
        service = labels.get("com.docker.compose.service", "")
        if container in c.name or service == container:
            matches.append(c)

    if not matches:
        raise NotFound(f"Container '{container}' not found.")
    if len(matches) > 1:
        choices = ", ".join(m.name for m in matches)
        raise ValueError(f"Container name is ambiguous. Matches: {choices}")

    return matches[0]


def _chaos_enabled() -> bool:
    return os.getenv("CHAOS_MODE_ENABLED", "false").lower() in {"1", "true", "yes"}


@tool
def list_runtime_containers(include_stopped: bool = False) -> str:
    """List containers visible to the SRE agent with health/status metadata."""
    try:
        client = _docker_client()
        containers = client.containers.list(all=include_stopped)
        if not containers:
            return "No containers found in Docker runtime."

        lines = []
        for c in containers:
            attrs = c.attrs or {}
            state = attrs.get("State", {})
            health = state.get("Health", {}).get("Status", "n/a")
            labels = attrs.get("Config", {}).get("Labels", {})
            compose_service = labels.get("com.docker.compose.service", "n/a")
            lines.append(
                f"- name={c.name} id={c.short_id} service={compose_service} "
                f"status={c.status} health={health}"
            )
        return "\n".join(lines)
    except APIError as exc:
        return f"Docker API error while listing containers: {exc}"
    except Exception as exc:
        return f"Failed to list containers: {exc}"


@tool
def get_container_logs(container: str, tail: int = 200, since_minutes: int = 15) -> str:
    """
    Read recent logs from a target container for incident triage.

    Args:
        container: Container name, compose service name, or container ID.
        tail: Max number of trailing lines to return.
        since_minutes: Limit logs to this recent window in minutes.
    """
    try:
        c = _find_container(container)
        since_ts = int((datetime.now(timezone.utc) - timedelta(minutes=since_minutes)).timestamp())
        raw = c.logs(stdout=True, stderr=True, tail=tail, since=since_ts)
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            return f"No logs available for container '{c.name}' in the selected time window."
        return text
    except NotFound as exc:
        return str(exc)
    except APIError as exc:
        return f"Docker API error while reading logs: {exc}"
    except Exception as exc:
        return f"Failed to read container logs: {exc}"


@tool
def get_container_stats(container: str) -> str:
    """
    Return a point-in-time CPU and memory snapshot for a container.

    Args:
        container: Container name, compose service name, or container ID.
    """
    try:
        c = _find_container(container)
        s: dict[str, Any] = c.stats(stream=False)

        cpu_total = s.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage", 0)
        precpu_total = s.get("precpu_stats", {}).get("cpu_usage", {}).get("total_usage", 0)
        system_total = s.get("cpu_stats", {}).get("system_cpu_usage", 0)
        presystem_total = s.get("precpu_stats", {}).get("system_cpu_usage", 0)
        cpu_count = s.get("cpu_stats", {}).get("online_cpus") or 1

        cpu_percent = 0.0
        cpu_delta = cpu_total - precpu_total
        system_delta = system_total - presystem_total
        if system_delta > 0 and cpu_delta > 0:
            cpu_percent = (cpu_delta / system_delta) * cpu_count * 100.0

        mem_usage = s.get("memory_stats", {}).get("usage", 0)
        mem_limit = s.get("memory_stats", {}).get("limit", 1)
        mem_percent = (mem_usage / mem_limit) * 100.0 if mem_limit else 0.0

        return (
            f"Container: {c.name}\n"
            f"CPU: {cpu_percent:.2f}%\n"
            f"Memory: {mem_usage / (1024 ** 2):.2f} MiB / {mem_limit / (1024 ** 2):.2f} MiB ({mem_percent:.2f}%)"
        )
    except NotFound as exc:
        return str(exc)
    except APIError as exc:
        return f"Docker API error while fetching stats: {exc}"
    except Exception as exc:
        return f"Failed to fetch container stats: {exc}"


@tool
def exec_container_command(container: str, command: str, timeout: int = 20) -> str:
    """
    Execute a diagnostic command inside a container.

    This tool is intended for read-only triage commands like:
    - ps aux
    - env
    - cat /path/to/config
    - curl localhost:port/health

    Args:
        container: Container name, compose service name, or container ID.
        command: Shell command to run inside the container.
        timeout: Max execution time in seconds.
    """
    try:
        c = _find_container(container)
        blocked = ["rm -rf", "shutdown", "reboot", "mkfs", ":(){:|:&};:"]
        lowered = command.lower()
        if any(token in lowered for token in blocked):
            return "Refused to run destructive command in triage mode."

        result = c.exec_run(["sh", "-lc", command], stdout=True, stderr=True, demux=False)
        output = (result.output or b"").decode("utf-8", errors="replace").strip()
        return (
            f"exit_code={result.exit_code}\n"
            f"output:\n{output or '(no output)'}"
        )
    except NotFound as exc:
        return str(exc)
    except APIError as exc:
        return f"Docker API error while running command: {exc}"
    except Exception as exc:
        return f"Failed to execute command in container: {exc}"


@tool
def chaos_restart_container(container: str) -> str:
    """
    Restart a target container to simulate outage/recovery in chaos drills.

    Requires CHAOS_MODE_ENABLED=true.

    Args:
        container: Container name, compose service name, or container ID.
    """
    if not _chaos_enabled():
        return "Chaos action blocked. Set CHAOS_MODE_ENABLED=true to enable fault injection."

    try:
        c = _find_container(container)
        c.restart(timeout=10)
        return f"Chaos action complete: restarted container '{c.name}'."
    except NotFound as exc:
        return str(exc)
    except APIError as exc:
        return f"Docker API error during restart: {exc}"
    except Exception as exc:
        return f"Failed to restart container: {exc}"

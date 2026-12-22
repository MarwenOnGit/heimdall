"""What the console reads from and changes in the cluster.

Everything goes through kubectl, with the access the person running the
console already has. The console holds no credentials of its own.
"""

import json
import os
import re
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import httpx
import yaml

from chaos.cluster import CONTEXT, NAMESPACE, PROMETHEUS, ROOT, kubectl
from heimdall.tools.redact import redact

LOKI = "/api/v1/namespaces/monitoring/services/loki:3100/proxy"
TIMEOUT = 20


class ClusterError(Exception):
    """A message fit to show in the console."""


def _run(*args: str, stdin: str | None = None, timeout: float = TIMEOUT) -> str:
    try:
        return kubectl(*args, stdin=stdin, timeout=timeout)
    except RuntimeError as e:
        # "kubectl <arguments> failed: <reason>": only the reason is of use,
        # and kubectl can put lines of its own debug log (E1222 14:00:23...) first.
        lines = str(e).split(" failed: ", 1)[-1].strip().splitlines()
        reason = [line for line in lines if not re.match(r"[EWI]\d{4} ", line)]
        raise ClusterError(reason[0] if reason else "kubectl failed") from e


def heimdall(*args: str) -> str:
    """Run a `heimdall` command in the pod."""
    try:
        return _run(
            "-n", "heimdall", "exec", "deploy/heimdall", "-c", "heimdall", "--", "heimdall", *args
        )
    except ClusterError as e:
        if str(e).startswith("usage: heimdall"):
            raise ClusterError("it is older than this console; run make up") from e
        raise


# ---------------------------------------------------------------- metrics


def _prometheus(endpoint: str, **params: str | int) -> list[dict[str, Any]]:
    raw = _run("get", "--raw", f"{PROMETHEUS}/api/v1/{endpoint}?{urlencode(params)}")
    rows: list[dict[str, Any]] = json.loads(raw)["data"]["result"]
    return rows


def _metrics(service: str | None) -> dict[str, str]:
    """PromQL for each metric, one series per service. These are the signals
    the alert rules and the verifier use."""
    ns = f'namespace="{NAMESPACE}"'
    only = f', service="{service}"' if service else ""
    deployment = f', deployment="{service}"' if service else ""
    app = f'{ns}, container!="", container!="linkerd-proxy"'
    # Pod metrics carry no service name; this recorded series maps them.
    by_service = (
        f"* on (namespace, pod) group_left (service) heimdall:pod_service:info{{{ns}{only}}}"
    )

    def replicas(metric: str) -> str:
        series = f"{metric}{{{ns}{deployment}}}"
        renamed = f'label_replace({series}, "service", "$1", "deployment", "(.+)")'
        return f"max by (service) ({renamed})"

    def limit(resource: str) -> str:
        # The smallest: during a rollout, the limit that binds.
        series = f'kube_pod_container_resource_limits{{{app}, resource="{resource}"}}'
        return f"min by (service) ({series} {by_service})"

    success = f"heimdall:service_success_rate:ratio_rate2m{{{ns}{only}}}"
    p95 = f"heimdall:service_latency_ms:p95_rate5m{{{ns}{only}}}"
    requests = f'response_total{{{ns}, direction="inbound"{only}}}'
    memory = f"container_memory_working_set_bytes{{{app}}}"
    cpu = f"rate(container_cpu_usage_seconds_total{{{app}}}[2m])"
    restarts = f"increase(kube_pod_container_status_restarts_total{{{ns}}}[10m])"
    return {
        "errors": f"100 * (1 - max by (service) ({success}))",
        "p95": f"max by (service) ({p95})",
        "requests": f"sum by (service) (rate({requests}[2m]))",
        "memory": f"max by (service) ({memory} {by_service})",
        "memory_limit": limit("memory"),
        "cpu": f"sum by (service) ({cpu} {by_service})",
        "cpu_limit": limit("cpu"),
        # Rounded: increase() extrapolates, so one restart comes out as 1.1.
        "restarts": f"round(sum by (service) ({restarts} {by_service}))",
        "ready": replicas("kube_deployment_status_replicas_available"),
        "replicas": replicas("kube_deployment_spec_replicas"),
    }


def _combined(service: str | None = None) -> str:
    """All metrics in one query, told apart by a `metric` label."""
    return " or ".join(
        f'label_replace({expr}, "metric", "{name}", "", "")'
        for name, expr in _metrics(service).items()
    )


def _number(value: str) -> float | None:
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def services() -> dict[str, dict[str, float | None]]:
    out: dict[str, dict[str, float | None]] = {}
    for row in _prometheus("query", query=_combined()):
        service, metric = row["metric"].get("service"), row["metric"]["metric"]
        if service:
            out.setdefault(service, {})[metric] = _number(row["value"][1])
    return dict(sorted(out.items()))


def series(service: str, start: float, end: float) -> dict[str, list[list[float | None]]]:
    step = max(15, int((end - start) / 120))
    rows = _prometheus(
        "query_range", query=_combined(service), start=int(start), end=int(end), step=step
    )
    return {r["metric"]["metric"]: [[t, _number(v)] for t, v in r["values"]] for r in rows}


def alerts() -> list[dict[str, Any]]:
    return [
        {
            "alertname": r["metric"].get("alertname"),
            "service": r["metric"].get("service"),
            "severity": r["metric"].get("severity"),
            "state": r["metric"].get("alertstate"),
        }
        for r in _prometheus("query", query='ALERTS{heimdall="true"}')
    ]


def rejected_webhooks() -> int:
    """Alert deliveries refused for a bad token since Heimdall last started."""
    rows = _prometheus("query", query="sum(heimdall_ingest_rejected_total)")
    return int(float(rows[0]["value"][1])) if rows else 0


# ------------------------------------------------------------------- logs


def logs(service: str, text: str, minutes: int, limit: int = 500) -> list[dict[str, str]]:
    """The newest matching lines, newest first. `heimdall` is its own log."""
    if service == "heimdall":
        raw = _run(
            "-n", "heimdall", "logs", "deploy/heimdall", "-c", "heimdall", "--timestamps",
            f"--since={minutes}m", f"--tail={limit}",
        )  # fmt: skip
        lines = [line.partition(" ") for line in raw.splitlines()]
        return [
            {"at": at, "service": "heimdall", "line": redact(line)}
            for at, _, line in reversed(lines)
            if text.lower() in line.lower()
        ]
    selector = f'namespace="{NAMESPACE}"' + (f', service="{service}"' if service else "")
    # JSON and LogQL quote strings the same way.
    found = f" |= {json.dumps(text, ensure_ascii=False)}" if text else ""
    end = time.time_ns()
    query = urlencode(
        {
            "query": f"{{{selector}}}{found}",
            "start": end - minutes * 60 * 10**9,
            "end": end,
            "limit": limit,
            "direction": "backward",
        }
    )
    data = json.loads(_run("get", "--raw", f"{LOKI}/loki/api/v1/query_range?{query}"))
    rows = [
        (int(ns), stream["stream"].get("service", ""), line)
        for stream in data["data"]["result"]
        for ns, line in stream["values"]
    ]
    rows.sort(reverse=True)
    return [
        {
            "at": datetime.fromtimestamp(ns / 10**9, UTC).isoformat(),
            "service": name,
            "line": redact(line),
        }
        for ns, name, line in rows[:limit]
    ]


# ------------------------------------------------------------------ state


def argo() -> dict[str, Any]:
    app = json.loads(_run("-n", "argocd", "get", "application", "boutique", "-o", "json"))
    status = app.get("status", {})
    operation = status.get("operationState", {})
    return {
        "sync": status.get("sync", {}).get("status"),
        "health": status.get("health", {}).get("status"),
        "revision": status.get("sync", {}).get("revision"),
        "phase": operation.get("phase"),
        "message": operation.get("message"),
        "auto_sync": "automated" in app["spec"].get("syncPolicy", {}),
        "history": [
            {"revision": h.get("revision"), "at": h.get("deployedAt")}
            for h in status.get("history", [])
        ],
    }


_PARTS: dict[str, Callable[[], Any]] = {
    "heimdall": lambda: json.loads(heimdall("state")),
    "argo": argo,
    "services": services,
    "alerts": alerts,
    "rejected_webhooks": rejected_webhooks,
}
DEPENDENCIES: dict[str, list[str]] = yaml.safe_load(
    (ROOT / "docs" / "dependencies.yaml").read_text()
)
_cache_lock = threading.Lock()
_cached: tuple[float, dict[str, Any]] = (0, {})


def state(max_age: float = 3) -> dict[str, Any]:
    """Every part of the front page. A part that cannot be read is None, with
    the reason under `errors`, so one broken service does not hide the rest.
    Cached briefly: several open tabs cost the cluster no more than one."""
    global _cached
    with _cache_lock:
        if time.monotonic() - _cached[0] < max_age and _cached[1]:
            return _cached[1]
        out: dict[str, Any] = {
            "at": datetime.now(UTC).isoformat(),
            "errors": {},
            "dependencies": DEPENDENCIES,
        }
        with ThreadPoolExecutor(len(_PARTS)) as pool:
            for name, part in {n: pool.submit(f) for n, f in _PARTS.items()}.items():
                try:
                    out[name] = part.result()
                except (ClusterError, ValueError, KeyError) as e:
                    out[name] = None
                    out["errors"][name] = str(e)[:300]
        out["reachable"] = len(out["errors"]) < len(_PARTS)
        _cached = (time.monotonic(), out)
        return out


# ---------------------------------------------------------------- changes


def _check_model(base_url: str, model: str, key: str) -> None:
    """One tiny request, so a wrong key or model is found now and not during
    the next incident."""
    try:
        reply = httpx.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "messages": [{"role": "user", "content": "Reply with: ok"}]},
            timeout=60,
        )
    except httpx.HTTPError as e:
        raise ClusterError(f"the provider could not be reached: {type(e).__name__}") from e
    if reply.status_code != 200:
        said = redact(reply.text.replace(key, "[key]"))[:300]
        raise ClusterError(f"the provider answered {reply.status_code}: {said}")


def set_model(base_url: str, model: str, key: str, min_interval: int) -> None:
    """Point Heimdall at another hosted model and restart it. An empty key
    keeps the stored one, which is only ever sent where it already went."""
    now = json.loads(heimdall("state"))
    busy = [
        i["id"]
        for i in now["incidents"]
        if i["state"] in ("investigating", "diagnosed", "planning", "executing", "verifying")
    ]
    if busy:
        raise ClusterError(f"Heimdall is working on {busy[-1]}; changing the model restarts it")
    if key:
        _check_model(base_url, model, key)
        try:
            done = subprocess.run(
                [str(ROOT / "infra" / "llm-api.sh"), base_url, model, str(min_interval)],
                env={**os.environ, "HEIMDALL_LLM_API_KEY": key},
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
        except subprocess.TimeoutExpired as e:
            raise ClusterError("storing the key took too long; is the cluster running?") from e
        if done.returncode != 0:
            raise ClusterError(re.sub(r"\x1b\[[0-9;]*m", "", done.stderr).strip()[:300])
    elif base_url != now["llm"]["base_url"]:
        raise ClusterError("a new provider needs its own key")
    else:
        data = {"model": model, "min_interval_seconds": str(min_interval)}
        _run("-n", "heimdall", "patch", "secret", "heimdall-llm", "--type", "merge",
             "-p", json.dumps({"stringData": data}))  # fmt: skip
    # The same two variables `make up` sets, and one restart to read the Secret.
    container = {
        "name": "heimdall",
        "env": [
            {"name": "HEIMDALL_LLM_PROVIDER", "value": "openai"},
            {"name": "HEIMDALL_LLM_MODEL", "value": model},
        ],
    }
    restarted = {"kubectl.kubernetes.io/restartedAt": datetime.now(UTC).isoformat()}
    template = {"metadata": {"annotations": restarted}, "spec": {"containers": [container]}}
    _run("-n", "heimdall", "patch", "deploy", "heimdall", "--type", "strategic",
         "-p", json.dumps({"spec": {"template": template}}))  # fmt: skip
    _run("-n", "heimdall", "rollout", "status", "deploy/heimdall", "--timeout=180s", timeout=190)


# ------------------------------------------------------------------ links

TOOLS = {
    "grafana": ("monitoring", "svc/kps-grafana", 80),
    "prometheus": ("monitoring", "svc/kps-prometheus", 9090),
    "alertmanager": ("monitoring", "svc/kps-alertmanager", 9093),
    "argocd": ("argocd", "svc/argocd-server", 80),
    "gitea": ("gitea", "svc/gitea-http", 3000),
    "shop": (NAMESPACE, "svc/frontend", 80),
}


class Forwards:
    """Port-forwards to the cluster's own web pages, opened when first used."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: dict[str, tuple[subprocess.Popen[str], str]] = {}

    def url(self, tool: str) -> str:
        with self._lock:
            if tool in self._open:
                process, url = self._open[tool]
                if process.poll() is None and self._answers(url):
                    return url
                process.terminate()
                process.wait(timeout=10)
            process, url = self._start(tool)
            self._open[tool] = (process, url)
            return url

    @staticmethod
    def _answers(url: str) -> bool:
        try:
            httpx.get(url, timeout=5)
        except httpx.HTTPError:
            return False  # the pod behind it was replaced
        return True

    @staticmethod
    def _start(tool: str) -> tuple[subprocess.Popen[str], str]:
        namespace, target, port = TOOLS[tool]
        process = subprocess.Popen(
            ["kubectl", "--context", CONTEXT, "-n", namespace, "port-forward",
             "--address", "127.0.0.1", target, f":{port}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )  # fmt: skip
        assert process.stdout is not None  # noqa: S101
        match = re.search(r"127\.0\.0\.1:(\d+)", process.stdout.readline())
        if not match:
            process.terminate()
            process.wait(timeout=10)
            raise ClusterError(f"{tool} is not reachable; is the cluster running?")
        # kubectl logs a line per connection; unread, they would fill the pipe
        # and stall the forward.
        threading.Thread(target=deque, args=(process.stdout, 0), daemon=True).start()
        return process, f"http://127.0.0.1:{match.group(1)}"

    def close(self) -> None:
        for process, _ in self._open.values():
            process.terminate()

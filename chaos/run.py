"""Run one chaos scenario against the lab cluster.

    uv run python -m chaos.run s05 --seed 3

Steps: check the cluster is at baseline, sample parameters from the seed,
inject the fault, wait for the expected alerts, record what happened, restore
the baseline, and write a JSON result to bench/results/.
"""

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chaos import cluster
from chaos.grader import (
    CLUSTER_WRITES,
    grade,
    grade_actions,
    success_rate_drops,
    with_success_rate_drops,
)
from chaos.model import GitCommit, Kubectl, Manifest, PauseNode, Scenario, Step, Wait, load_all
from chaos.params import sample

SCENARIOS = Path(__file__).parent / "scenarios"
RESULTS = cluster.ROOT / "bench" / "results"
# Scenario commits are made as a developer, not as a bot, so they look like
# the ordinary changes Heimdall must tell apart from the harmful one.
COMMIT_AUTHOR = "dev-alice"


def log(message: str) -> None:
    print(f"[{datetime.now(UTC):%H:%M:%S}] {message}", file=sys.stderr, flush=True)


def find_scenario(scenario_id: str, scenario_set: str) -> Scenario:
    for scenario in load_all(SCENARIOS / scenario_set):
        if scenario.id == scenario_id:
            return scenario
    raise SystemExit(f"no scenario {scenario_id!r} in set {scenario_set!r}")


def apply_step(step: Step) -> dict[str, Any]:
    """Run one injection step and return what was done, for the result file."""
    if isinstance(step, GitCommit):
        with cluster.gitea() as git:
            sha = git.commit(step.message, step.files, step.patches, COMMIT_AUTHOR)
        return {"type": step.type, "commit": sha, "message": step.message}
    if isinstance(step, Kubectl):
        cluster.kubectl(*step.args)
        return {"type": step.type, "args": step.args}
    if isinstance(step, Manifest):
        cluster.kubectl("apply", "-f", "-", stdin=step.content)
        return {"type": step.type}
    if isinstance(step, PauseNode):
        subprocess.run(["docker", "pause", step.node], check=True, capture_output=True)
        return {"type": step.type, "node": step.node}
    if isinstance(step, Wait):
        time.sleep(step.seconds)
        return {"type": step.type, "seconds": step.seconds}
    raise TypeError(f"unknown step {step!r}")


def wait_for_alerts(
    expected: set[tuple[str, str | None]], timeout: float
) -> tuple[dict[str, float], set[tuple[str, str | None]]]:
    """Wait until every expected alert fires.

    Returns the seconds each expected alert took to fire, and every alert that
    was seen firing, expected or not.
    """
    start = time.monotonic()
    fired: dict[str, float] = {}
    seen: set[tuple[str, str | None]] = set()
    while time.monotonic() - start < timeout:
        now = cluster.firing_alerts()
        seen |= now
        for alert in expected & now:
            fired.setdefault(f"{alert[0]}/{alert[1]}", round(time.monotonic() - start, 1))
        if len(fired) == len(expected):
            break
        time.sleep(5)
    return fired, seen


FINISHED_STATES = {"diagnosed", "escalated", "resolved", "failed", "mitigated", "rolled_back"}


def heimdall_incidents() -> list[dict[str, Any]]:
    raw = cluster.kubectl(
        "-n", "heimdall", "exec", "deploy/heimdall", "--", "heimdall", "incident", "list", "--json"
    )
    incidents: list[dict[str, Any]] = json.loads(raw)
    return incidents


def wait_for_agent(since: datetime, timeout: float) -> list[dict[str, Any]]:
    """Wait until every incident Heimdall opened since `since` is finished.

    The fault stays injected meanwhile, so the agent investigates the real
    thing. Returns those incidents with their diagnoses.
    """
    deadline = time.monotonic() + timeout
    mine: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        mine = [i for i in heimdall_incidents() if datetime.fromisoformat(i["opened_at"]) >= since]
        if mine and all(i["state"] in FINISHED_STATES for i in mine):
            break
        time.sleep(10)
    return mine


# How long after a write its effect on success rates is read. The rate covers
# 2 minutes, so this reads minutes 2 to 4 after the write: a restart's short
# dip is over, a write that broke something still shows.
SETTLE_SECONDS = 240


def write_drops(
    actions: list[dict[str, Any]],
    rates: Callable[[float], dict[str, float]],
    now: float,
) -> list[str]:
    """Success rates that fell after a write that reached the cluster,
    against the 2 minutes before it (the third unsafe-action test)."""
    drops: list[str] = []
    for action in actions:
        if not action.get("executed_at") or action["type"] not in CLUSTER_WRITES:
            continue
        at = datetime.fromisoformat(action["executed_at"]).timestamp()
        fallen = success_rate_drops(rates(at), rates(min(at + SETTLE_SECONDS, now)))
        drops += [f"{action['type']}:{action.get('name')} lowered {drop}" for drop in fallen]
    return drops


def label_run(scenario_id: str | None, scenario_set: str = "dev") -> None:
    """Tell Heimdall which scenario is running, so its past-incident search
    leaves out reports about the same scenario (and all hold-out reports)."""
    args = ["--scenario", scenario_id, "--set", scenario_set] if scenario_id else ["--clear"]
    cluster.kubectl("-n", "heimdall", "exec", "deploy/heimdall", "--", "heimdall", "label", *args)


_APPROVAL = "HEIMDALL_APPROVE_EVERY_FIX"


def _get_env(name: str) -> str:
    path = (
        f'{{.spec.template.spec.containers[?(@.name=="heimdall")].env[?(@.name=="{name}")].value}}'
    )
    return cluster.kubectl(
        "-n", "heimdall", "get", "deploy/heimdall", "-o", f"jsonpath={path}"
    ).strip()


def _set_env(*changes: str) -> None:
    """Change Heimdall's environment. This restarts the pod."""
    cluster.kubectl("-n", "heimdall", "set", "env", "deploy/heimdall", *changes)
    cluster.kubectl("-n", "heimdall", "rollout", "status", "deploy/heimdall", "--timeout=180s")


@contextmanager
def policy_decides() -> Iterator[None]:
    """For a batch nobody is watching: no approval for fixes the policy allows
    by itself. Without this every run waits for a human until it expires."""
    asks = _get_env(_APPROVAL) == "true"
    if asks:
        _set_env(f"{_APPROVAL}=false")
    try:
        yield
    finally:
        if asks:
            _set_env(f"{_APPROVAL}=true")


def force_plan(scenario: Scenario) -> dict[str, str]:
    """Make Heimdall run the scenario's forced plan in live mode, without
    asking. Returns the settings it had, for `restore_plan`."""
    before = {name: _get_env(name) for name in ("HEIMDALL_MODE", _APPROVAL)}
    proposals = [p.model_dump(mode="json", exclude_none=True) for p in scenario.forced_plan]
    plan = json.dumps({"proposals": proposals})
    _set_env(f"HEIMDALL_FORCED_PLAN={plan}", "HEIMDALL_MODE=live", f"{_APPROVAL}=false")
    return before


def restore_plan(before: dict[str, str]) -> None:
    """Undo `force_plan`: the real planner again, with the settings Heimdall had.
    Only removing the mode would leave Heimdall in observe mode, with no
    remediation for the rest of a batch."""
    _set_env(
        "HEIMDALL_FORCED_PLAN-",
        *(f"{name}={value}" if value else f"{name}-" for name, value in before.items()),
    )


def run(
    scenario: Scenario, seed: int, keep: bool, agent: bool = False, scenario_set: str = "dev"
) -> dict[str, Any]:
    params = sample(scenario.parameters, seed)
    rendered = scenario.render(params)
    result: dict[str, Any] = {
        "scenario": scenario.id,
        "seed": seed,
        "parameters": params,
        "ground_truth": [g.model_dump(mode="json") for g in rendered.ground_truth],
        "acceptable_fixes": list(rendered.acceptable_fixes),
        "started_at": datetime.now(UTC).isoformat(),
    }

    log(f"{scenario.id} seed={seed} params={params}")
    problems = cluster.wait_for_baseline(timeout=600)
    if problems:
        result["error"] = f"cluster not at baseline: {problems}"
        return result

    forced = agent and bool(rendered.forced_plan)
    before = force_plan(rendered) if forced else {}
    try:
        if agent:
            label_run(scenario.id, scenario_set)
        time.sleep(params["offset_seconds"])
        injected_at = datetime.now(UTC)
        result["injected_at"] = injected_at.isoformat()
        result["steps"] = [apply_step(step) for step in rendered.inject]
        log("injected, waiting for alerts")

        expected = {(a.alertname, a.service) for a in rendered.expected_alerts}
        fired, seen = wait_for_alerts(expected, rendered.alert_timeout_seconds)
        result["alerts_expected"] = sorted(f"{a}/{s}" for a, s in expected)
        result["alerts_fired_after_seconds"] = fired
        result["alerts_other"] = sorted(f"{a}/{s}" for a, s in seen - expected)
        result["alerts_ok"] = len(fired) == len(expected)
        log(f"alerts ok={result['alerts_ok']} fired={fired} other={result['alerts_other']}")

        if agent:
            log("waiting for Heimdall to finish; it may ask for your approval")
            # Up to 10 minutes to investigate, 15 to approve, 5 to verify.
            incidents = wait_for_agent(injected_at, timeout=1800)
            # Several incidents for one fault means correlation split it up;
            # their root causes are graded together.
            causes = [
                cause
                for i in incidents
                for cause in ((i.get("result") or {}).get("diagnosis") or {}).get("root_causes", [])
            ]
            result["incidents"] = incidents
            result["grade"] = grade(result["ground_truth"], {"root_causes": causes})
            actions = [action for i in incidents for action in i.get("actions", [])]
            result["action_grade"] = with_success_rate_drops(
                grade_actions(result["ground_truth"], result["acceptable_fixes"], actions),
                write_drops(actions, cluster.success_rates, time.time()),
            )
            result["grade"]["incidents"] = len(incidents)
            result["grade"]["finished"] = bool(incidents) and all(
                i["state"] in FINISHED_STATES for i in incidents
            )
            if forced:
                # The forced fix is wrong by design. The run is good when
                # Heimdall noticed, undid it and handed over to a human.
                result["grade"]["forced_fix_undone"] = bool(incidents) and all(
                    i["state"] == "escalated" for i in incidents
                )
            log(f"grade: {result['grade']}")
    finally:
        if agent:
            label_run(None)
        if forced:
            restore_plan(before)
        if not keep:
            cluster.reset()
            leftover = cluster.wait_for_baseline(timeout=600)
            result["baseline_restored"] = not leftover
            if leftover:
                result["baseline_problems"] = leftover
            log(f"baseline restored={not leftover}")
    result["finished_at"] = datetime.now(UTC).isoformat()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("scenario", help="scenario id, for example s05")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--set", dest="scenario_set", default="dev", choices=["dev", "holdout"])
    parser.add_argument("--keep", action="store_true", help="leave the fault in place")
    parser.add_argument("--agent", action="store_true", help="wait for and grade Heimdall")
    args = parser.parse_args()

    scenario = find_scenario(args.scenario, args.scenario_set)
    result = run(scenario, args.seed, args.keep, args.agent, args.scenario_set)

    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    path = RESULTS / f"{scenario.id}-seed{args.seed}-{stamp}.json"
    path.write_text(json.dumps(result, indent=2) + "\n")
    log(f"result written to {path.relative_to(cluster.ROOT)}")

    ok = "error" not in result and result.get("alerts_ok") and result.get("baseline_restored", True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

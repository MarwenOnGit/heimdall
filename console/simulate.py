"""Start and stop simulations: the chaos runner, one scenario at a time.

The runner is a separate process that outlives the console, because it has to
put the cluster back when it ends. It holds a lock file while it runs, so a
restarted console finds it again and a second one is never started.
"""

import fcntl
import json
import os
import signal
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chaos.cluster import ROOT
from chaos.model import load_all
from chaos.params import sample

RESULTS = ROOT / "bench" / "results"
REPORTS = ROOT / "simulation" / "runs"
WORK = ROOT / ".cache" / "console"

_lock = threading.Lock()


class SimulationError(Exception):
    pass


def past_runs() -> dict[str, list[dict[str, Any]]]:
    """Saved runs of Heimdall itself, per scenario, oldest first."""
    runs: dict[str, list[dict[str, Any]]] = {}
    for path in [*RESULTS.glob("*.json"), *RESULTS.glob("*/*.json")]:
        try:
            r = json.loads(path.read_text())
        except ValueError:
            continue
        if r.get("agent", "heimdall") != "heimdall" or not r.get("grade"):
            continue
        reports = [
            str(p.relative_to(REPORTS))
            for i in r.get("incidents", [])
            for p in REPORTS.glob(f"*/{r['scenario']}-seed{r['seed']}-{i['id']}.md")
        ]
        grade = r["grade"]
        problem = None
        if not r.get("alerts_ok"):
            problem = "Not every expected alert fired"
        elif not r.get("baseline_restored"):
            problem = "The cluster was not restored"
        elif grade.get("answered_unknown") or not grade.get("reported"):
            problem = "Heimdall reached no diagnosis"
        runs.setdefault(r["scenario"], []).append(
            {
                "at": r["started_at"],
                "seed": r["seed"],
                "config": r.get("config"),
                "diagnosis": grade.get("reported", []),
                "correct": bool(grade.get("correct")),
                # None: the whole path worked, from the fault to a diagnosis
                # to a healthy cluster. That is what "tested" means here.
                "problem": problem,
                "asked_for_approval": any(
                    a.get("decision") == "require_approval"
                    for i in r.get("incidents", [])
                    for a in i.get("actions", [])
                ),
                "reports": reports,
            }
        )
    for found in runs.values():
        found.sort(key=lambda r: r["at"])
    return runs


def _seed(runs: list[dict[str, Any]]) -> int | None:
    """The seed of the best tested run: a seed fixes the fault's parameters,
    so another one would be a different, untested fault."""
    tested = [r for r in runs if r["problem"] is None]
    best = [r for r in tested if r["correct"]] or tested
    return best[-1]["seed"] if best else None


def catalog() -> list[dict[str, Any]]:
    past, out = past_runs(), []
    for scenario in load_all(ROOT / "chaos" / "scenarios" / "dev"):
        runs = past.get(scenario.id, [])
        seed = _seed(runs)
        # Described with the values this seed gives, so it says what will happen.
        s = scenario.render(sample(scenario.parameters, 1 if seed is None else seed))
        alerts = [f"{a.alertname} {a.service or ''}".strip() for a in s.expected_alerts]
        out.append(
            {"id": s.id, "description": s.description, "expected_alerts": alerts, "seed": seed,
             "runs": runs}
        )  # fmt: skip
    return out


def _running() -> bool:
    WORK.mkdir(parents=True, exist_ok=True)
    with (WORK / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def _last() -> dict[str, Any] | None:
    try:
        last: dict[str, Any] = json.loads((WORK / "run.json").read_text())
    except (FileNotFoundError, ValueError):
        return None
    return last


def status() -> dict[str, Any]:
    with _lock:
        running, last = _running(), _last()
    log = WORK / "run.log"
    lines = log.read_text(errors="replace").splitlines()[-200:] if log.exists() else []
    return {"running": running, "last": last, "log": lines}


def start(scenario: str) -> None:
    seed = _seed(past_runs().get(scenario, []))
    if seed is None:
        raise SimulationError(
            f"{scenario} has no successful test run, so it cannot be started here"
        )
    WORK.mkdir(parents=True, exist_ok=True)
    with _lock, (WORK / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise SimulationError("a simulation is already running") from e
        with (WORK / "run.log").open("w") as log:
            # The child inherits the lock and holds it until it exits. Its own
            # session keeps a Ctrl-C meant for the console away from it.
            process = subprocess.Popen(
                [sys.executable, "-m", "chaos.run", scenario, "--seed", str(seed), "--agent"],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                pass_fds=[lock.fileno()],
                start_new_session=True,
            )
        _save({"scenario": scenario, "seed": seed, "pid": process.pid,
               "started_at": datetime.now(UTC).isoformat(), "stopping": False})  # fmt: skip


def stop() -> None:
    """Interrupt the run. The runner then removes the fault and waits for the
    cluster to be healthy, so this must reach it only once."""
    with _lock:
        last = _last()
        if not _running() or last is None:
            raise SimulationError("no simulation is running")
        if last["stopping"]:
            raise SimulationError("already stopping; the cluster is being restored")
        _save({**last, "stopping": True})
        # The lock is held, so this process is alive and the id is its own.
        os.kill(last["pid"], signal.SIGINT)


def _save(run: dict[str, Any]) -> None:
    (WORK / "run.json").write_text(json.dumps(run))


def report(name: str) -> str | None:
    """A saved postmortem, by the name `catalog` gave it."""
    known = {str(p.relative_to(REPORTS)): p for p in REPORTS.glob("*/*.md")}
    path: Path | None = known.get(name)
    return path.read_text() if path else None

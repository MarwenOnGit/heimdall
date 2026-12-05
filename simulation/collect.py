"""Copy each simulation run's postmortems out of the cluster.

    uv run python -m simulation.collect <config>

Reads bench/results/<config>/*.json (written by bench.run_bench) and, for every
incident a run opened, saves Heimdall's own report to
simulation/runs/<config>/<scenario>-seed<seed>-<incident>.md. The audit log
lives in the pod, so this must run while the cluster is up; files already
saved are skipped.
"""

import argparse
import json
from pathlib import Path

from chaos.cluster import kubectl

ROOT = Path(__file__).parents[1]


def postmortem(incident_id: str) -> str:
    return kubectl(
        "-n", "heimdall", "exec", "deploy/heimdall", "-c", "heimdall", "--",
        "heimdall", "incident", "postmortem", incident_id,
    )  # fmt: skip


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("config", help="a directory name under bench/results/")
    args = parser.parse_args()

    out = ROOT / "simulation" / "runs" / args.config
    out.mkdir(parents=True, exist_ok=True)
    for path in sorted((ROOT / "bench" / "results" / args.config).glob("*.json")):
        result = json.loads(path.read_text())
        for incident in result.get("incidents", []):
            target = out / f"{result['scenario']}-seed{result['seed']}-{incident['id']}.md"
            if target.exists():
                continue
            try:
                target.write_text(postmortem(incident["id"]))
                print(f"saved {target.relative_to(ROOT)}")
            except RuntimeError as error:
                print(f"{incident['id']}: {error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

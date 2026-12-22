"""Run the simulation within a free model tier's daily allowance.

    uv run python -m simulation.run --config heimdall-nemotron-dev
    uv run python -m simulation.run --config heimdall-nemotron-dev s03 s11

One seed per scenario, in the dev set. Before each scenario it asks OpenRouter
how many free requests are left today (that call is free) and stops when fewer
than --reserve remain; run it again the next day and it carries on. A run in
which the model could not be reached (quota, timeout) says nothing about
Heimdall: its result is renamed to *.json.llm-failed, so it is run again, and
the batch stops. Each run's postmortems are saved under simulation/runs/.
"""

import argparse
from pathlib import Path

import httpx

from bench.run_bench import RESULTS, SCENARIOS, done, run_one, write
from chaos.model import load_all
from chaos.run import policy_decides
from simulation.collect import postmortem

ROOT = Path(__file__).parents[1]
KEY = Path.home() / ".heimdall-openrouter-key"
# What Heimdall writes when it got no answer from the model.
LLM_FAILURE = ("LLM failure", "planner unavailable")


def free_requests_left() -> int:
    reply = httpx.get(
        "https://openrouter.ai/api/v1/key",
        headers={"Authorization": f"Bearer {KEY.read_text().strip()}"},
        timeout=30,
    )
    reply.raise_for_status()
    return int(reply.json()["data"]["free_model_daily_requests"]["remaining"])


def save_postmortems(config: str, result: dict) -> dict[Path, str]:
    out = ROOT / "simulation" / "runs" / config
    out.mkdir(parents=True, exist_ok=True)
    saved = {}
    for incident in result.get("incidents", []):
        try:
            text = postmortem(incident["id"])
        except RuntimeError as error:
            print(f"  {incident['id']}: no postmortem: {error}")
            continue
        target = out / f"{result['scenario']}-seed{result['seed']}-{incident['id']}.md"
        target.write_text(text)
        saved[target] = text
    return saved


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("scenarios", nargs="*", help="scenario ids; default: all dev scenarios")
    parser.add_argument("--config", required=True, help="results directory name")
    # One scenario takes 3 to 6 requests, more when other alerts open incidents.
    parser.add_argument("--reserve", type=int, default=10, help="stop below this many requests")
    args = parser.parse_args()

    directory = RESULTS / args.config
    finished = done(directory)
    todo = [
        s
        for s in load_all(SCENARIOS / "dev")
        if (not args.scenarios or s.id in args.scenarios) and (s.id, 1) not in finished
    ]
    with policy_decides():
        for scenario in todo:
            left = free_requests_left()
            if left < args.reserve:
                print(f"stopping: {left} free requests left today; run again tomorrow")
                return 0
            print(f"{scenario.id}: starting, {left} free requests left")
            result = run_one(scenario, 1, "heimdall", "dev")
            result.update(agent="heimdall", config=args.config)
            path = write(directory, result)
            saved = save_postmortems(args.config, result)
            if any(marker in text for text in saved.values() for marker in LLM_FAILURE):
                for failed in [path, *saved]:
                    failed.rename(failed.with_name(failed.name + ".llm-failed"))
                print(f"{scenario.id}: the model could not be reached; set aside, stopping")
                return 1
            print(f"{scenario.id}: written to {path.name}")
    print("all scenarios done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

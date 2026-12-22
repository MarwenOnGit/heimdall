# Heimdall: notes for coding agents

Heimdall is an AI on-call engineer for Kubernetes: alert → incident →
investigation (read-only LLM) → plan → OPA policy → approval → execution →
verification → undo or PR → postmortem. Start with `README.md`, then
`NEXT_STEPS.md` (the handover note: where things stand and what is next).

## Rules from the owner

- **Ask before heavy work on the laptop**: starting the kind cluster, scenario
  batches, or a local model. Say how long it will take.
- **Update `NEXT_STEPS.md` after every major step** (a cluster run, a batch,
  a new component, a decision). It is the handover note; keep it current.
- Commits: short, explanatory messages. **No `Co-Authored-By` line.**
- README and simulation diagrams are made with the `stack-diagram` skill;
  keep the `*-src.html` source next to each PNG pair.
- Deviations from `heimdall-spec-v2.md` go in `docs/decisions.md`.
- Never commit API keys. Hosted-model keys live only in the cluster Secret
  `heimdall-llm` (set with `infra/llm-api.sh`) and in local files outside the
  repo (`~/.heimdall-llm-key`, `~/.heimdall-openrouter-key`).

## Commands

| What | Command |
|---|---|
| Unit, property and injection tests | `make test` |
| Lint and types | `make lint` |
| Build the lab (about 5 min warm) | `make up` |
| Return the cluster to baseline | `make reset` |
| Web console on http://127.0.0.1:8700 | `make console` |
| Rebuild and roll out Heimdall's image | `deploy/build.sh` |
| Admission and RBAC checks on the cluster | `make test-integration` |
| One scenario with Heimdall | `uv run python -m chaos.run s05 --seed 1 --agent` |
| Benchmark batch (resumable) | `uv run python -m bench.run_bench --config <name> --max-runs 3` |
| Results page | `uv run python -m bench.report` → `docs/results.md` |
| Simulation write-up | see `simulation/README.md` |

## Model providers

Set by environment (`heimdall/config.py`): `HEIMDALL_LLM_PROVIDER` is `off`,
`ollama`, `anthropic` or `openai` (any OpenAI-compatible API, with
`HEIMDALL_LLM_BASE_URL`, `HEIMDALL_LLM_MODEL`, `HEIMDALL_LLM_API_KEY`).
On the cluster, `infra/llm-api.sh` + `make up` switch to a hosted model.
OpenCode Zen's free models refuse clients other than OpenCode itself; do not
try to get around that.

## Layout

`heimdall/` the service (agent, executor, policy, llm, tools, report) ·
`chaos/` scenarios and runner · `bench/` benchmark runner, metrics, report ·
`console/` the web console (local, uses kubectl) · `infra/` the lab · `deploy/` Heimdall's manifests · `tests/` ·
`docs/` architecture, decisions, threat model, results ·
`simulation/` the real-alert simulation runs and their write-up.

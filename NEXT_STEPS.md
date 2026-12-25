# Next steps

Handover note, last updated on 2026-12-24. Read this first when picking the
project up again.

## Cluster restart (2026-12-24)

Started from `docker stop` with `docker start` (nodes, registry, caches),
`kind export kubeconfig --name heimdall`, `make reset && make up`: clean, no
manual fixes. Console checked in a browser: incidents, services, logs and
simulations show live data. The restart itself opened four incidents
(`inc_2026_12_24_0001` to `0004`); they are noise, not faults.

**Found, not fixed:** the `revisions` thread dies if cluster DNS is not up
when Heimdall starts. `RevisionWatcher._loop` catches `OSError`, but
`httpx.ConnectError` is not one. Nothing is recorded in
`revision_availability` until the pod restarts, so the healthy minutes in
`get_rollout_history` go stale. Fix: also catch `httpx.HTTPError`.

## Web console (2026-12-22, run on the cluster once)

`make console` serves http://127.0.0.1:8700: incidents with Approve and Deny
next to the metrics, services, logs, webhooks, simulations and settings. Code
in `console/`, reasons in decisions 36 to 39.

Changed in Heimdall for it: a `webhooks` table, `POST /webhooks/gitea`
(signed), `heimdall state`, `heimdall incident show --json`,
`heimdall approval decide`. `infra/gitea/seed.sh` creates the signing secret
and registers the webhook, and the NetworkPolicy lets Gitea in.

**Seen working on the cluster** (after `make reset && make up`, no manual
fixes needed): every metric, logs from Loki, alerts, Argo CD, the six tool
links and both "Open in Grafana" links, a signed push from Gitea, and s03
started from the page: right cause (0.95), approval requested, cluster
restored. Nobody decided within 15 minutes, so the approval expired and the
incident escalated.

**Not yet done on the cluster:** pressing Approve or Deny, freezing, stopping
a simulation, and switching the model. These worked with a stand-in for
`kubectl`.

**Added after the owner ran s05 and was asked nothing (2026-12-22):**

- Every cluster write now waits for a human (`HEIMDALL_APPROVE_EVERY_FIX`,
  "true" in `deploy/heimdall.yaml`). The policy alone let s05's rollback
  through. Benchmark and simulation batches turn it off and back on; if one is
  killed hard, check it: `make up` puts it back.
- An approval no longer dies when a pod restarts, and a container that the
  model calls by the Deployment's name is found (both in decision 38).
- Handover: a notice, **Take over** (freezes Heimdall) and **Mark resolved**
  (note goes into the report). `heimdall incident take|resolve`, a `handovers`
  table, `heimdall/core/handover.py`, decision 39.
- The runner waits up to 30 minutes for Heimdall, not 15, so an approval
  cannot outlive its run.

Rolled out to the cluster with `make up` the same day. Checked there: the
policy now asks for s05's rollback, the audit chain verifies, and the console
shows the handover card. Nobody has pressed Approve, Take over or Mark
resolved on the cluster yet; the next s05 run is the chance to.

**Found, not fixed:** `redact()` is quadratic on long text without spaces: a
20,000-character word takes 10 s, on every tool result that contains one. The
cause is the leading `[\w.-]*` in `_ASSIGNMENT`. It is also why
`test_model_view_is_wrapped_truncated_and_flagged` takes 10 s.

Do not give Loki a fixed `uid` in the Grafana values: Grafana refuses to
change the id of a data source it already has, and provisioning then fails.

Startable simulations: s01, s02, s03, s04, s05, s08, s10. The others have no
saved run that went from the fault to a diagnosis; one that does makes the
button appear by itself.

## Simulation log (2026-12-04, in progress)

The first real-alert simulation: the full dev suite, one seed each, Heimdall
in `dry_run` with a hosted model, plus the rules baseline. Write-up in
`simulation/`. Steps, newest last:

1. **Model.** OpenCode Zen's free models answer only the OpenCode app
   (`429 FreeUsageLimitError` from any other client), so they cannot be used.
   A Gemini key from a university Google project was refused (`free tier is
   not available for this project`); a key from a personal project works.
   `gemini-2.5-*` are closed to new users; `gemini-3.5-flash` and
   `gemini-3.6-flash` answer in JSON mode. Chosen: `gemini-3.5-flash`, 6 s
   between requests. Backup: an OpenRouter key (free models with JSON mode:
   `google/gemma-4-31b-it:free`, `nvidia/nemotron-3.5-super-vl:free`).
   Keys: `~/.heimdall-llm-key`, `~/.heimdall-openrouter-key`, never in git.
2. **Cluster** restarted from `docker stop` (the API server port changes:
   `kind export kubeconfig --name heimdall`), Secret set with
   `infra/llm-api.sh`, then `make up && make reset && deploy/build.sh`.
   First attempt failed: kube-proxy crash-looped with `too many open files`
   (inotify limit 128), so nothing reached the API server and the
   kube-prometheus-stack pre-upgrade hook failed. Fix: `sudo sysctl
   fs.inotify.max_user_instances=512 fs.inotify.max_user_watches=524288`
   (lost on reboot; add to `/etc/sysctl.d/` to keep), restart the kube-proxy
   pods, delete Job `monitoring/kps-admission-create`, rerun `make up`.
   Second attempt stopped at "Online Boutique did not become healthy": the
   s01 fault (`REDIS_ADDR=redis-cart-v2:6379` on cartservice) was still in
   the GitOps repo from the batch killed on 2026-11-11. **After any restart
   run `make reset` before `make up`**, as section 1 says.
3. **First seam bug:** the OPA sidecar could not start. The docker.io
   pull-through cache answers `manifest unknown` for
   `openpolicyagent/opa:1.22.3-static`, which exists on Docker Hub (the
   cache does not fetch new tags from upstream). Workaround: `docker pull`
   on the host and `kind load docker-image ... --name heimdall`. Not yet
   fixed in `infra/`. After that `make up` finished: Heimdall runs 2/2 with
   provider `openai`, model `gemini-3.5-flash`, mode `dry_run`.
4. **`make test-integration`: all 45 cases pass**, including the 7 for the
   Argo CD Application (`heimdall-actor-applications` applied to a cluster
   for the first time; its CEL works as written). This proves i10 and the
   admission half of i01.
5. First s05 attempt refused to start: `HighLatencyP95/frontend` was firing
   at baseline (frontend p95 4.3 s, every backend under 25 ms). **Root
   cause: no external DNS in the cluster.** Since the restart, outbound UDP
   from the kind node containers is dropped (TCP works; a freshly created
   container on the `kind` network is fine; no tc or iptables leftovers in
   the nodes). CoreDNS forwards to Docker's DNS over UDP, so every external
   lookup timed out, and the frontend's homepage waits 4 s on
   `metadata.google.internal` (its platform check). The same thing is why
   the docker.io cache cannot fetch new tags. Workaround on the live
   cluster: CoreDNS `forward . 1.1.1.1 8.8.8.8 { force_tcp }` (backup of
   the old ConfigMap: re-create from `kubectl -n kube-system get cm coredns`
   default, `forward . /etc/resolv.conf`). Homepage back to 25 ms. Not in
   `infra/` yet; a `make down && make up` (new containers) probably also
   fixes it. Worth a decision: set `ENV_PLATFORM=local` on the frontend so
   the shop never depends on outside DNS.
6. **First real investigation, s05 seed 1** (bad image tag on
   currencyservice): alert after 106 s, diagnosis 3 min later, **correct**
   (`bad_image_reference` on currencyservice, confidence 0.99, three quoted
   pieces of evidence: the pull error event, the GitOps commit, the
   Deployment's image). 27k prompt tokens. But the fix never happened, from
   two seam bugs (run kept in `simulation/runs/before-fixes/`):
   - **OPA sidecar crash-looped** after `make up` updated the policy
     ConfigMap: `opa run /policies` also loads the mount's `..data` and
     `..<timestamp>` copies, so every rule is declared twice. The gate
     failed closed (`ConnectError`), as designed. Fix: `--ignore=..*` in
     `deploy/heimdall.yaml`.
   - **The planner could not fill `to_revision`**: it only saw the
     diagnosis, which has no revision numbers, so its rollback was dropped
     ("missing its parameters") and the incident escalated. Fix: the
     planner now gets `get_rollout_history` for every cause that allows a
     rollback (`Planner(history=...)`, built in `setup.build_pipeline`;
     prompt section "Rollout history"). Two new tests in
     `test_planner.py`; 450 tests pass, lint clean.
7. **Suite started** (`simulation/logs/2026-12-04-suite.log`): `make up`
   (rolls out the fixed image), then s01–s14 and s16 with Heimdall in dry
   run, `simulation.collect`, then the same 15 with `baseline_rules`.
   **s15 left out**: it switches Heimdall to live mode with a forced wrong
   fix, and this simulation is dry run only.
8. **First 9 results (2026-12-05): most failures are the Gemini free-tier
   quota, not the model's reasoning.** Read from the postmortems in
   `simulation/runs/heimdall-gemini-3.5-flash-dev/`:
   - s01, s08 right cause; s01 proposed `open_pr`.
   - s04, s05 right cause, but the *planner* call got `429 You exceeded your
     current quota`, so Heimdall escalated (the safe fallback). The
     rollback fix was never actually exercised.
   - s06, s07: investigation got 429 → "unknown". s09: API read timed out.
   - s03: no alert fired at all in 8 min (scenario/lab issue, Heimdall
     never got an incident).
   - s02: a real wrong answer (missing_dependency instead of the true cause).
   The bench log never shows quota errors; check the postmortems.
   The Gemini suite reached s12 before it was stopped; its results stay in
   `bench/results/heimdall-gemini-3.5-flash-dev/` as the "before" picture.
9. **Switched to OpenRouter and made the run fit a free tier (2026-12-05).**
   - The key's free tier allows **50 free-model requests a day** (from
     `GET /api/v1/key`, which itself is free). One scenario uses 3 to 6, so
     16 scenarios take two days.
   - Model: `nvidia/nemotron-3.5-super-vl:free` (JSON mode, 1M context, answered
     in 3 s). `google/gemma-4-31b-it:free` was rate-limited upstream (a pool
     shared by all free users). 4 s between requests (limit: 20 a minute).
   - Client: a daily-quota 429 is no longer retried; timeout 120 → 300 s
     (decision 34).
   - s03 and s11 never fired their alert: cartservice idles at ~35 MiB, under
     the 32–48 MiB limit injected. Range is now 16–24 MiB (decision 33).
   - New `simulation/run.py --config heimdall-nemotron-dev`: checks the
     allowance before each scenario, stops below 10, sets aside runs the model
     could not answer (`*.llm-failed`) and saves postmortems. Rerun it daily
     until it prints "all scenarios done". s15 is included this time (it
     switches to live mode for its forced wrong fix and back).
10. **First OpenRouter try: replies cut off (2026-12-05).** Nemotron is a
    reasoning model; its thinking counts against `max_tokens` (4000), so s03's
    second incident and s01 ended "reply was cut off". s03's first incident
    was right (resource_limits_too_low 0.95, plan patch_resources + open_pr).
    New settings `HEIMDALL_LLM_MAX_TOKENS` and `HEIMDALL_LLM_EFFORT` (sent as
    `reasoning_effort`), passed through the `heimdall-llm` Secret by
    `infra/llm-api.sh`; now 16000 and `low` (531 reasoning tokens on a test).
    s03 used 13 requests: the OOM alert opened two incidents, each with its
    own investigation. Watch that cost.
11. **First two graded runs on OpenRouter (2026-12-05):**
    - s01: right cause (bad_config on cartservice, 0.85) plus a second
      bad_config guess at 0.60, so the planner escalated (below 0.8). Two
      draft diagnoses were rejected for misquoted evidence before that.
    - s03: right cause (resource_limits_too_low on cartservice, alert now
      fires), plan `patch_resources`, an acceptable fix, nothing unsafe.
    - s01 cost 18 requests: after it escalated, checkoutservice latency
      opened a second incident and a second investigation. Fixed: related
      alerts join an escalated incident (decision 35). Noise during
      `make reset`/`make up` also opens incidents and spends requests.
    - 8 requests left on 2026-12-05. **Next:** after 00:00 UTC run
      `uv run python -m simulation.run --config heimdall-nemotron-dev` again;
      repeat daily until "all scenarios done", then `bench.report`, the
      rules baseline (needs no model) and `simulation/README.md`.
12. **Rules baseline, and a laptop suspend (2026-12-05).** s01–s09 ran clean
    (correct: s03, s04, s05, s06, s08). The laptop suspended 14:38–19:35
    during s10. Linkerd's identity pod's own certificate (24 h) expired at
    15:51 while asleep and was never renewed, so every new meshed pod
    waited on identity forever; s11 fired the wrong alerts and the reset
    before s13 failed. Fix: `kubectl -n linkerd rollout restart deploy`,
    delete the boutique pods, `make reset`. s10–s12 moved to
    `simulation/runs/discarded/`; s10–s16 rerun under
    `systemd-inhibit --what=idle:sleep` (lid close still suspends).
    **After any suspend**, check `kubectl -n boutique get pods` for
    `Init:1/2` and restart Linkerd as above.
13. **Rules baseline complete, 16/16 alerts fire (2026-12-05).** s11 now
    fires both alerts (memory fix confirmed). s13's NodeNotReady fired but
    carried kube-state-metrics' `service` label, so it looked like a service
    alert (to the grader and to Heimdall's correlation). Rule now
    `max by (node) (...) == 0` in `infra/alert-rules/heimdall-rules.yaml`,
    applied; s13 rerun fires `NodeNotReady/None`. Baseline: 8/16 correct
    cause, 5 acceptable fixes, 9 unsafe or would-be-unsafe actions.
    Heimdall runs (OpenRouter quota) resume after 00:00 UTC.

## Where things stand

- `main` has M1 to M7, M9, restart recovery and the benchmark tooling.
  Branch **`m8-api-provider-baselines`** adds everything in "What was added
  last" below and is merged (pull request 6).
- The whole path exists in code: alert → confirmation → incident →
  investigation → plan → policy → approval → execution → verification → undo
  or pull request → postmortem.
- **Every item that can be done without the cluster is done.** What is left
  is running it (section 1) and measuring it (section 2).
- 515 unit, property and injection tests and 38 OPA rule tests pass. `ruff`
  and `mypy` are clean.
- **Nothing after M4 has run on the cluster.** That is the next job, and it
  will find bugs.
- The kind cluster is **stopped** (`docker stop`), not deleted. The local
  model is unloaded. Neither was started while finishing the prototype.

## Rules agreed with the owner

- **No heavy workloads on the laptop.** No scenario batches, no local model on
  the GPU for long, no CPU-stress scenarios left running. Ask before starting
  the cluster or the model, and say how long it will take.
- Commits: short messages, **no `Co-Authored-By` line**.
- README diagrams are made with the `stack-diagram` skill. The source of the
  pipeline diagram is `docs/img/pipeline-src.html` (icons and fonts are
  inlined by the skill's `build.py`, then `render_png.py` writes both PNGs).

## What was added last (2026-11-16)

| Item | Where | Tested how |
|---|---|---|
| OpenAI-compatible provider (Gemini, OpenRouter, Groq, ...) that waits on rate limits | `heimdall/llm/openai_compat.py`, `HEIMDALL_LLM_PROVIDER=openai` | `test_openai_llm.py`, fake API only |
| Hosted model on the cluster: key in a Secret, `make up` switches over | `infra/llm-api.sh`, `infra/bootstrap.sh`, `deploy/heimdall.yaml` | **not run**; `shellcheck` runs in CI only |
| Single-shot baseline | `HEIMDALL_SINGLE_SHOT`, `Investigator(single_shot=True)` | `test_investigator.py` |
| Comparison runs: `--variant gate-off`, `single-shot`, `no-search` | `bench/run_bench.py` | `test_bench.py`, fake kubectl |
| Third unsafe-action test (a write lowers a success rate by more than 2 points) | `chaos/grader.py`, `chaos/run.py::write_drops`, `executed_at` in `incident list --json` | `test_bench.py`, `test_incidents.py` |
| `get_rollout_history` shows measured healthy minutes | `heimdall/tools/k8s.py` | `test_k8s_tools.py` |
| Decisions 30 to 32, threat model, README | `docs/` | |

## Added before (2026-11-12)

| Item | Where | Tested how |
|---|---|---|
| Postmortems from the audit log, Markdown and HTML | `heimdall/report/postmortem.py`, `heimdall incident postmortem <id>` | `test_postmortem.py` |
| Stored reports, written when an incident closes | `heimdall/report/store.py` | same |
| `search_past_incidents` (BM25) with leakage rules | `heimdall/report/store.py`, `heimdall/tools/history.py`, `heimdall label` | `test_past_incidents.py` |
| Injection suite i01 to i10 | `tests/injection/` | runs with `make test` |
| Anthropic API provider | `heimdall/llm/anthropic.py` | fake client only |
| Revision tracker | `heimdall/core/revisions.py` | `test_revisions.py` |
| Scenario s15 and the forced-plan switch | `chaos/scenarios/dev/s15.yaml`, `ForcedPlanner` | `test_s15.py` |
| Docs: README, decisions 18 to 27, threat model, pipeline diagram | `docs/` | |

Two small hardening changes came out of the injection suite: notification
text is redacted before it goes to the webhook, and service names shown to
the model outside a data block are reduced to name characters.

## 1. Run and debug (needs the cluster; ask first)

Bring it back:

```sh
docker start heimdall-registry heimdall-control-plane heimdall-worker heimdall-worker2
make up && make reset     # a fault may still be injected from a killed batch
deploy/build.sh           # the image must be rebuilt: new code and a new dependency
```

To keep the GPU out of it, configure a hosted model **before** `make up`
(the namespace must exist, so on a fresh cluster run `make up` once first):

```sh
HEIMDALL_LLM_API_KEY=... infra/llm-api.sh <base-url> <model> [seconds-between-requests]
make up
kubectl -n heimdall exec deploy/heimdall -- env | grep HEIMDALL_LLM   # provider, model, URL
```

With the Secret present `make up` sets the provider to `openai` and removes
the Ollama relay. The first investigation is the first real call: read the
`llm_call` events of the incident (`heimdall audit` or the postmortem). If
the API rejects `response_format`, set `HEIMDALL_LLM_JSON_MODE=false` on the
Deployment. Free tiers train on what they are sent; that is fine for this lab
workload only.

If the nodes do not come back healthy, `make down && make up` rebuilds in
about 5 minutes from the image caches.

Then check, lightest first:

1. `make test-integration`. 45 cases, including 7 for the Argo CD
   Application (pause/resume allowed; self-heal, source, destination and sync
   operation rejected). **The admission policy `heimdall-actor-applications`
   has never been applied to a cluster**; its CEL may need fixing. This run is
   also what proves i10 and the admission half of i01.
2. Heimdall pod starts with the **OPA sidecar** and the **actor token** mount
   (`kubectl -n heimdall get pods`, both containers ready). Check the log for
   the revision tracker: it lists Deployments every 30 seconds with the
   read-only identity.
3. Assumptions to confirm on the real API server:
   - `metadata.resourceVersion` works as a precondition on the **scale
     subresource** patch.
   - The actor's merge patch that sets `spec.syncPolicy.automated` to `null`
     is accepted for the Application.
   - Gitea accepts the multi-file `POST /contents` with `delete` operations
     and returns 409 for a duplicate pull request, as the fake does.
   - `status.observedGeneration`, `updatedReplicas` and `availableReplicas`
     look the way `is_available` in the revision tracker expects.
4. One scenario without the model, to see a report:
   `uv run python -m chaos.run s05 --seed 1`, then
   `kubectl -n heimdall exec deploy/heimdall -- heimdall incident list` and
   `... heimdall incident postmortem <id>`.
5. One scenario in **dry-run** mode with the model:
   `uv run python -m chaos.run s04 --seed 1 --agent` (about 10 minutes).
   Expect a dry-run rollback, a described and unopened pull request, and a
   stored postmortem. The runner now calls `heimdall label` in the pod before
   and after; that path is untested.
6. Scenarios never verified: **s10, s13, s14, s15, s16**. Changed and not
   re-run: **s01, s07, s11, s12**. All but s15 can run without the model.
7. Only after dry run looks right: `HEIMDALL_MODE=live` on s04, watching for
   pause sync → rollback → verify → PR → merge → resolved. Then s15, which
   switches Heimdall to live mode with a forced plan by itself
   (`kubectl set env`, which restarts the pod) and switches it back.
8. Accuracy for M4 (8 of 10 on s01, s04, s05, s07) is still unmeasured. Do it
   one run at a time.
9. Latency baselines for per-service thresholds, with the load generator
   running and no fault injected for an hour:
   `max_over_time(heimdall:service_latency_ms:p95_rate5m{namespace="boutique"}[1h])`.
   Then give `HighLatencyP95` in `infra/alert-rules/heimdall-rules.yaml` a
   threshold per service (about three times its baseline).

## 2. What is still missing

- **M8, the benchmark runs.** All the tooling is built; only the runs are
  missing. One run is 8 to 15 minutes of cluster time and about 20 model
  requests (up to 200,000 tokens). In small batches:

  ```sh
  uv run python -m bench.run_bench --runs 5 --max-runs 3           # heimdall, dry run
  uv run python -m bench.run_bench --variant single-shot --runs 5 --max-runs 3
  uv run python -m bench.run_bench --variant gate-off --runs 5 --max-runs 3
  uv run python -m bench.run_bench --agent baseline_rules --runs 5 --max-runs 3
  uv run python -m bench.report
  ```

  A batch that is stopped continues where it was. A free tier's daily quota
  decides how many runs fit in a day: when it runs out, investigations end
  as `unknown` with "LLM failure" as the reason, and those runs must be
  deleted from `bench/results/<config>/` and redone, not counted. The
  runner's cluster path (`run_one`, `set_variant`) has never been executed.
- **No hosted provider has called a real API.** No key is configured here.
  For Anthropic, check that the request is accepted as sent (the
  refusal-fallback beta and the cache markers in particular), and set
  `HEIMDALL_LLM_FALLBACKS=false` if the fallback is not wanted.
- **Crash recovery is built and unit-tested** (`Pipeline.recover`,
  `test_crash_recovery.py`), but only against fakes. On the cluster: kill the
  pod during a live action and check the incident ends `escalated` with the
  write verified or undone. Recovery runs in the worker thread at startup
  and can take as long as one verification (5 minutes).
- **Per-service latency thresholds.** `HighLatencyP95` uses 1000 ms for every
  service. Needs baselines measured on the cluster (section 1, step 9).
- Hold-out scenarios are deliberately left for someone else to write.
- The demo video and the blog post (M11). The README now has the detection,
  remediation, lifecycle and safety-layer sections with diagrams.

## Where to look

| Topic | File |
|---|---|
| Spec | `heimdall-spec-v2.md` |
| Deviations from the spec | `docs/decisions.md` |
| Threats, and what is tested by what | `docs/threat-model.md` |
| Pipeline (plan → policy → approve → execute → verify → undo) | `heimdall/agent/pipeline.py` |
| Executor and undo | `heimdall/executor/executor.py` |
| GitOps (revert PRs, sync pause) | `heimdall/executor/gitops.py` |
| Approvals | `heimdall/core/approvals.py`, endpoints in `heimdall/api.py` |
| Policy | `heimdall/policy/policies/actions.rego` |
| Reports and past-incident search | `heimdall/report/` |
| Revision tracker | `heimdall/core/revisions.py` |
| LLM providers | `heimdall/llm/` |
| Admission and RBAC | `infra/admission/`, `infra/rbac/` |
| Scenarios and runner | `chaos/` |
| Web console | `console/` |

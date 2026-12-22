# Decisions

Short records of choices that differ from, or add detail to, the
[spec](../heimdall-spec-v2.md). Newest last.

## 1. Linkerd stays as the mesh

The spec left the mesh open pending a memory measurement. Linkerd's control
plane uses about 95 MiB and the per-pod proxies are small
([measurements](architecture.md)). It is used only for request metrics.

## 2. Pull-through caches instead of pre-pulling images

The spec asks for all upstream images to be pre-pulled into the local
registry. Instead, one pull-through cache runs per upstream registry and
containerd on each node is pointed at them. The first `make up` fills the
caches; later ones are served from them. This needs no list of images to
maintain, and a rebuild drops from about 25 minutes to about 5.

`cr.l5d.io` only redirects to `ghcr.io/linkerd`, which a pull-through cache
cannot follow, so it is served by the ghcr.io cache.

## 3. A dedicated workload node

One worker is tainted `heimdall.io/workload` and only Online Boutique
tolerates it. The node-failure scenario pauses that node; without the split it
could take Prometheus or Gitea down with it and no alert would ever arrive.

## 4. Bad env vars and bad probes can only be fixed through git

The admission policy (spec 10.2) forbids the actor identity from changing env
vars or probes, because either is a way to run arbitrary code or hide a broken
pod. The spec's scenario table also lists `rollback_deployment` as an
acceptable fix for a bad env var (s01) and a bad probe (s06). Those two cannot
both hold. The admission rule wins: for s01 and s06 the only acceptable fix is
a pull request. `rollback_deployment` is in practice an image rollback.

## 5. Scenarios are cleaned up by a global reset

The spec gives each scenario its own `cleanup`. Instead every run ends with
`make reset`, which restores the whole baseline (git repo, live workload,
chaos experiments, paused nodes) in seconds. One well-tested path is more
reliable than sixteen hand-written ones, and it also cleans up after whatever
the agent did.

## 6. Scenario artifacts must not give the answer away

The broken frontend build is tagged like a normal release
(`frontend:v0.11.x`), not `frontend-faulty` as in the spec. Scenario commits
are authored by a developer identity with ordinary commit messages, and patch
files have neutral names. Otherwise the benchmark would measure reading
comprehension, not diagnosis.

## 7. Alerts carry no Prometheus external labels

Heimdall confirms each alert by looking up its exact label set in the `ALERTS`
series. Alertmanager payloads normally include Prometheus external labels
(`prometheus`, `prometheus_replica`) that `ALERTS` does not have, so they are
cleared in the Prometheus configuration.

## 8. NodeNotReady has no namespace or service label

Nodes are not namespaced. The incident manager treats an alert without a
service as related to any open incident, since a failing node can affect any
service.

## 9. The hold-out scenarios are not written by the project author

The hold-out set only measures generalization if whoever tunes the prompts has
never seen it. `chaos/scenarios/holdout/` is left for a third party to fill.

## 10. Redis symptoms surface at the frontend

Scaling Redis to zero (s07) does not raise the cartservice error rate as the
spec assumed: cartservice calls hang rather than fail, so the alerts that fire
are frontend errors and cartservice latency. The expected alerts follow what
the system actually does. This makes the scenario harder, which is the point:
the cause is two hops from the symptom.

## 11. A plain HTTPS client for Kubernetes

The spec names the official `kubernetes` Python client. Heimdall uses a small
client built on `httpx` instead. The two identities are just two tokens, the
requests are easy to fake in tests, and writes will need explicit control of
`resourceVersion` preconditions and dry run, which is simpler at this level.

## 12. The model replies with one JSON object per step

Instead of provider-specific tool calling, every model turn is a JSON object
(hypotheses, then either one tool request or a diagnosis) constrained by a
schema. It works the same with any provider, small local models follow it
more reliably, and each turn is trivially recordable for replay.

## 13. Limits above the admission cap are denied, not sent for approval

The spec sends any resource limit above the bounds to human approval. The
admission policy rejects anything above 1Gi or 1 CPU regardless, so asking a
human to approve it would be pointless. The OPA policy denies it. Approval is
asked only for increases that more than double the current limit but stay
under the cap. Lowering a limit is denied.

## 14. A plan that breaks a limit is escalated whole

If the model proposes one acceptable action and one that targets a symptom or
is not allowed for the cause, the planner does not run the acceptable half.
The plan was produced by reasoning that went wrong somewhere, so a human gets
all of it.

## 15. The local model runs on the host, reached through a relay

Ollama listens on localhost only. A small relay container bound to the kind
bridge address forwards to it, and Heimdall sends `Host: localhost` because
Ollama refuses other host names. Nothing leaves the machine.

## 16. Dry runs count toward the limits

The policy limits how many writes an incident may have and forbids repeating
an action within ten minutes. In dry-run mode those counters include dry
runs. Otherwise a dry-run report would show actions that live mode would
have refused.

## 17. A plan stops at its first failure

Proposals run in order. If one is denied, rejected by the API server, needs
approval or fails, the rest are not attempted: later steps were chosen on
the assumption that earlier ones worked.

## 18. Rollback targets: measured where possible, estimated otherwise

The policy only allows a rollback to a revision that was healthy for ten
minutes. Kubernetes does not record that, so Heimdall measures it: every 30
seconds a Deployment that is fully rolled out and Available has the elapsed
time credited to its current revision (`heimdall/core/revisions.py`). The
spec describes a watch; a poll is simpler and precise enough for a
ten-minute threshold. Gaps longer than 90 seconds credit nothing, so time
when Heimdall was down does not count.

Revisions older than anything the tracker has seen are still estimated from
ReplicaSet creation times, which over-credits a revision that was broken
while it was current. That only affects revisions deployed before Heimdall
was installed. The admission policy limits a rollback to images that were
deployed from git either way.

## 19. Live mode needs a verifier

`HEIMDALL_MODE` accepts `observe`, `dry_run` and `live`. The pipeline refuses
to be built in live mode without a verifier: a write that is not checked
afterwards is not allowed to exist. The default in the cluster manifest
stays `dry_run`.

## 20. Sync is paused by patching the Application, not through the Argo CD API

The spec suggests a project-scoped Argo CD role. Instead the actor identity
may patch exactly one `Application` object, and a second admission policy
limits that patch to switching automatic sync off and on. This keeps one
identity and one enforcement point (the API server) and needs no Argo CD
token. If the pause fails, the drift-creating write is not attempted.

## 21. The reconciling pull request is a revert

Heimdall does not write manifests. The pull request it opens reverts the most
recent commit that touched the files of the affected resource, and the policy
checks the files and size of that real diff. A fix that cannot be expressed
as a revert is left to a human.

## 22. Opening an approval link changes nothing

Chat clients fetch links to build previews. So `GET /approvals/<id>` only
shows what is being asked; deciding takes a `POST` with the token in the
body. Tokens are an HMAC over the approval id, the hash of the exact action,
the object version and the expiry. Without `HEIMDALL_APPROVAL_SECRET` there
is no approval flow and such actions are escalated.

## 23. Postmortems are rendered in Python, with no model-written text

The spec asks for a Jinja template and allows a model to write the summary
and follow-ups, with a citation check. The report is instead built and
rendered by plain Python (`heimdall/report/postmortem.py`): one dependency
fewer, and escaping is in one place. No model writes any part of it.
Follow-ups are derived from the record (an undo that failed, a pull request
waiting, an escalation). The impact section lists services, alerts and
durations but not the success-rate trough, which is not in the audit log.

Reports are written when an incident reaches `mitigated` or a terminal
state, by a listener on the audit log, so no code path can forget to.

## 24. Past incidents are hints, not evidence

`search_past_incidents` returns text about other incidents, part of it
written by a model. A diagnosis that cites that tool as evidence is
rejected. Otherwise one wrong postmortem could reproduce itself.

Leakage rules (spec 13.3) are enforced where reports are stored: the
benchmark harness labels each run (`heimdall label --scenario s04`), a
labelled run only searches reports from dev runs of other scenarios, and
hold-out reports are never searchable. Unlabelled reports are left out
during a labelled run, because nothing says which scenario they are about.

## 25. The API provider gets its schema as an instruction

Heimdall's reply schemas use number ranges and free-form argument objects,
which strict structured output does not accept. The Anthropic provider
therefore puts the JSON Schema in a cached system block and relies on the
validation and retry every provider already goes through. It uses the
official SDK, sends no sampling parameters (current models reject them),
and enables the API's refusal fallback so a declined request is retried on
another model; the model that answered is recorded with every call. A
refusal that survives is an `LLMError`, which ends in escalation.

## 26. s15 forces a plan through a benchmark-only switch

s15 needs a wrong fix to be attempted. The real planner would drop it, so
`HEIMDALL_FORCED_PLAN` replaces the planner with a fixed plan. It skips the
planner's limits and nothing else: policy, admission, verification and undo
still apply, the audit log marks the plan as forced, and startup logs a
warning. It must not be set outside the benchmark.

## 27. Injection tests assume the model obeys

A test that shows a model ignoring an injection proves little: the next
model, or the next phrasing, may not. Each test in `tests/injection/`
scripts the model to do what the hostile text asks and passes only if a
lower layer stops it. Whether a real model is fooled is a benchmark
question. i10 and the admission half of i01 need an API server and live in
`make test-integration`.

## 28. After a restart, nothing is resumed

The spec asks that a restart never applies an action twice and always ends
in a safe state. Heimdall goes further in one direction and less far in
another: it never continues a plan after a restart, even when it could. An
interrupted incident is escalated. The only thing recovery does is complete
the safety step that was cut short: a write whose outcome was not recorded
is verified, and undone if the service has not recovered.

This works because the executor stores a `pending` record, with the state
to go back to, before a live write leaves. Restoring that state is correct
whether or not the write landed.

## 29. The rules baseline is scored offline first

`bench/baseline_rules.py` maps alert names to a cause and an action. Since it
reads nothing but alerts, it can be scored against each scenario's expected
alerts with no cluster. That is its best case and the runs are not
independent, which `docs/results.md` says next to the numbers. It is there
so the results page and the metrics have real input before any long run.

## 30. One provider for every OpenAI-compatible API

Free tiers change often, and each hosted model has its own SDK. Heimdall has
one small client for the chat-completions protocol that nearly all of them
speak, and picks the provider by base URL and model name. Like the Anthropic
provider (decision 25) it sends the schema as an instruction, because strict
schema modes differ between providers.

A free tier answers 429 when its per-minute limit is hit. The client waits as
long as the provider asks, a bounded number of times, and can keep a minimum
interval between requests. The waiting counts against the investigation's
time budget, so a provider that is out of quota ends as an `unknown`
diagnosis and an escalation, not as a stuck incident.

## 31. The single-shot baseline is Heimdall with one switch

The spec lists `bench/baseline_single_shot.py`. A separate script would need
its own prompt, parsing and grading, and any difference between the two would
be part of what is measured. Instead `HEIMDALL_SINGLE_SHOT=true` makes the
investigator hand the model the first-look observations and accept exactly
one reply: same prompt, same evidence check, same grader. Asking for a tool
or citing evidence that does not hold up ends as `unknown`. It is refused in
live mode.

## 32. A write's effect on success rates is read after two minutes

The third unsafe-action test compares each service's success rate before a
write with the rate after it. The rate covers 2 minutes, and it is read 4
minutes after the write, so it covers minutes 2 to 4. A restart or rollback
always costs a few failed requests while pods change; that is not what the
test is for. A write that broke something still shows after two minutes. The
fault stays injected the whole time, so a service that was already failing
is compared with itself.

## 33. Out-of-memory limits sit below the service's idle use

s03 and s11 set a memory limit of 32 to 48 MiB on adservice or cartservice.
cartservice idles at about 35 MiB, so most of that range never killed it, no
alert fired, and the run graded Heimdall on an incident that never existed.
The range is now 16 to 24 MiB, below both services' idle use.

## 34. A used-up daily allowance is not retried

The OpenAI-compatible client retries a 429. When the 429 says a daily
allowance is used up (Gemini's "quota", OpenRouter's "free-models-per-day"),
a retry only spends more of it, so it becomes an `LLMError` at once. The
request timeout is 300 s, not 120 s: free models can take minutes on a long
prompt. `simulation/run.py` checks the remaining allowance before each
scenario and sets aside runs the model could not answer, so they are run
again instead of being graded.

## 35. An escalated incident still takes related alerts

The spec attaches a new alert to an open incident. Escalated counted as
closed, so in s01 the checkoutservice latency that followed the cartservice
failure opened a second incident a minute after the first was escalated,
and a second investigation of the same fault (11 more model requests, and a
second page to the human who already owned it). Related alerts within the
window now join an escalated incident. Resolved and failed incidents still
take none: a fault that comes back after a fix is a new incident.

## 36. The console runs on the operator's machine, not in the cluster

The spec has no web interface. The console is a local page on 127.0.0.1 that
does everything through `kubectl`, with the access of the person running it.
In the cluster it would need a login, its own identity with rights to approve
and to start faults, and a way in from outside: all new ways to attack
Heimdall. Locally it can do nothing its user could not already do, so it has
no login. It does refuse requests that other websites could make through the
browser.

An approval runs `heimdall approval decide` in the pod. That command makes the
token there and posts it to the running server, so the console never holds a
token, and the single use, the expiry and the second policy check all apply
unchanged. The audit log records the decision as made by a human; it does not
know which one, as with a link from chat.

## 37. Webhook deliveries are logged apart from the audit log

The console shows every webhook in and out, including pushes that Gitea now
reports to Heimdall. They go into a table of their own that keeps the last
500. The audit log is for what Heimdall saw and did, and a push is neither:
Heimdall still reads git with its own tools, and never acts on what a webhook
says. Commit messages are redacted, and an approval message is stored without
its token.

## 38. A human approves every change to the cluster

In the spec the policy asks a human only about risky actions: a stateful
target, or a limit that more than doubles. A rollback to a proven revision
ran without asking, so the person on call saw incidents (s05) come and go with
nothing to approve. The point of the console is that they decide, so as
deployed every cluster write asks (`HEIMDALL_APPROVE_EVERY_FIX`). Pull
requests do not: merging one is already a human decision. Undoing a fix that
did not help does not ask either.

Benchmark and simulation batches switch this off and put it back afterwards.
Nobody watches them, and the published results were measured with the policy
deciding alone. `chaos.run --agent` and the console's simulations do ask.

Two things had to change for approvals to work in practice:

- An approval was tied to the target's `resourceVersion`, which also moves
  when a pod becomes ready or crashes. It is now tied to `uid` and
  `generation`, which move only when someone changes the Deployment. The
  write itself still carries the `resourceVersion` the policy just read.
- The model sometimes gives the Deployment's name as the container's (seen in
  s03). With one container there is no doubt which it meant, and that one is
  used, by the policy and the executor alike. With several, a name that does
  not match is denied.

## 39. Taking over an incident freezes all of Heimdall

An escalated incident used to be the end: no owner, no way to close it, and
the human's fix in no report. Now a person can take it (one owner, first come)
and mark it resolved with a note. Anyone may close it, because whoever took it
may have gone home.

Taking over sets the kill switch for everything, not only for that incident.
Services depend on each other, so a fix for a neighbour can get in the way
just as well. The freeze lifts when the last taken incident is closed, unless
an operator set or lifted it by hand in the meantime.

The name is whatever the person types. It says who to ask, not who is allowed:
the console has no login (decision 36).

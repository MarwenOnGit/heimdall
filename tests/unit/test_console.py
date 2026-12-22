"""The web console, with a stand-in for kubectl. No cluster is touched."""

import json
import signal
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from console import cluster, simulate
from console.app import create_app

PAGE = {"X-Heimdall-Console": "1"}
STATE = {
    "incidents": [{"id": "inc_1", "state": "escalated"}],
    "llm": {"base_url": "https://old.example/v1"},
}


class Kubectl:
    """Answers `heimdall state` and records everything else."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.down: tuple[str, ...] = ()
        self.state = STATE

    def __call__(self, *args: str, stdin: str | None = None, timeout: float | None = None) -> str:
        self.calls.append(args)
        if any(word in " ".join(args) for word in self.down):
            raise RuntimeError(
                f"kubectl {' '.join(args)} failed: E1222 14:00:23 x.go:1] noise\nit is down\nmore"
            )
        if args[-1] == "state":
            return json.dumps(self.state)
        if args[:2] == ("get", "--raw"):
            return json.dumps({"data": {"result": []}})
        if "application" in args:
            return json.dumps({"spec": {}, "status": {"sync": {"status": "Synced"}}})
        return "approved\n"


@pytest.fixture
def kubectl(monkeypatch: pytest.MonkeyPatch) -> Kubectl:
    fake = Kubectl()
    monkeypatch.setattr(cluster, "kubectl", fake)
    return fake


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project folder of its own, whose runner only sleeps."""
    (tmp_path / "chaos").mkdir()
    (tmp_path / "chaos" / "__init__.py").touch()
    (tmp_path / "chaos" / "run.py").write_text(
        "import sys, time\nprint(sys.argv[1:], flush=True)\ntime.sleep(20)\n"
    )
    monkeypatch.setattr(simulate, "ROOT", tmp_path)
    monkeypatch.setattr(simulate, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(simulate, "WORK", tmp_path / "work")
    (tmp_path / "results").mkdir()
    return tmp_path


@pytest.fixture
def page(kubectl: Kubectl, work: Path) -> Iterator[TestClient]:
    # As under uvicorn, which handles SIGINT itself. A test run started in the
    # background ignores it, and so would the runner started from here.
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    with TestClient(create_app(), base_url="http://127.0.0.1:8700") as client:
        yield client
    signal.signal(signal.SIGINT, before)


def saved(work: Path, seed: int, *, at: str, correct: bool = True, **changes: object) -> None:
    run = {"scenario": "s03", "seed": seed, "started_at": at, "alerts_ok": True,
           "baseline_restored": True, "incidents": [],
           "grade": {"reported": ["x"], "correct": correct}, **changes}  # fmt: skip
    (work / "results" / f"{seed}.json").write_text(json.dumps(run))


# ------------------------------------------------------------------ guards


def test_another_website_can_neither_read_nor_act(page: TestClient, kubectl: Kubectl) -> None:
    approve = {"decision": "approve"}
    assert page.post("/api/approvals/abc123", json=approve).status_code == 403
    assert page.post("/api/freeze", json={"frozen": True}).status_code == 403
    assert page.get("/api/state", headers={"Host": "evil.example"}).status_code == 400
    assert kubectl.calls == []


def test_the_page_may_not_load_or_be_framed_by_anything_else(page: TestClient) -> None:
    policy = page.get("/").headers["content-security-policy"]
    assert "default-src 'self'" in policy and "frame-ancestors 'none'" in policy
    assert "unsafe" not in policy


@pytest.mark.parametrize(
    "url",
    [
        '/api/metrics?service=x"}&start=1&end=2',
        "/api/metrics?service=ok&start=5&end=1",
        "/api/logs?service=a}b",
        "/api/logs?minutes=99999",
        "/api/incidents/--db",
        "/incidents/..%2Fx/postmortem",
        "/reports/../../README.md",
        "/open/nope",
        "/open/grafana?path=@evil.example",
    ],
)
def test_odd_input_never_reaches_the_cluster(page: TestClient, kubectl: Kubectl, url: str) -> None:
    assert page.get(url).status_code in (404, 422)
    assert kubectl.calls == []


# --------------------------------------------------------------- decisions


def test_a_decision_runs_in_the_pod(page: TestClient, kubectl: Kubectl) -> None:
    reply = page.post("/api/approvals/abc123", json={"decision": "approve"}, headers=PAGE)

    assert reply.json() == {"status": "approved"}
    assert kubectl.calls[0][-4:] == ("approval", "decide", "abc123", "approve")


def test_a_refused_decision_says_why(page: TestClient, kubectl: Kubectl) -> None:
    kubectl.down = ("decide",)
    reply = page.post("/api/approvals/abc123", json={"decision": "reject"}, headers=PAGE)

    assert reply.status_code == 502
    assert reply.json() == {"detail": "it is down"}


def test_taking_over_and_closing_run_in_the_pod(page: TestClient, kubectl: Kubectl) -> None:
    where = "/api/incidents/inc_2026_12_22_0001"
    assert page.post(f"{where}/take", json={"by": "-Sam"}, headers=PAGE).status_code == 200
    done = {"by": "Sam", "note": "--note\n$(reboot)"}
    assert page.post(f"{where}/resolve", json=done, headers=PAGE).status_code == 200

    take, resolve = kubectl.calls
    assert take[-4:] == ("incident", "take", "inc_2026_12_22_0001", "--by=-Sam")
    assert resolve[-2:] == ("--by=Sam", "--note=--note\n$(reboot)")


@pytest.mark.parametrize(
    ("url", "body"),
    [
        ("/api/incidents/inc_1/take", {"by": ""}),
        ("/api/incidents/inc_1/resolve", {"by": "Sam"}),
        ("/api/incidents/inc_1/resolve", {"by": "Sam", "note": "x" * 1001}),
        ("/api/incidents/--db/take", {"by": "Sam"}),
    ],
)
def test_an_incomplete_handover_never_reaches_the_cluster(
    page: TestClient, kubectl: Kubectl, url: str, body: dict[str, str]
) -> None:
    assert page.post(url, json=body, headers=PAGE).status_code in (404, 422)
    assert kubectl.calls == []


# ----------------------------------------------------------------- reading


def test_one_broken_part_does_not_hide_the_rest(page: TestClient, kubectl: Kubectl) -> None:
    kubectl.down = ("argocd",)
    state = page.get("/api/state?fresh=true").json()

    assert state["errors"] == {"argo": "it is down"}
    assert state["argo"] is None and state["heimdall"] == STATE and state["reachable"]


def test_a_heimdall_without_these_commands_says_to_update(
    page: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def old(*_: str, **__: object) -> str:
        raise RuntimeError("kubectl exec failed: usage: heimdall [-h] {serve,audit} ...\nerror: x")

    monkeypatch.setattr(cluster, "kubectl", old)
    assert "run make up" in page.get("/api/state?fresh=true").json()["errors"]["heimdall"]


def test_a_stopped_cluster_is_reported_as_such(page: TestClient, kubectl: Kubectl) -> None:
    kubectl.down = ("",)
    assert page.get("/api/state?fresh=true").json()["reachable"] is False


def test_log_lines_are_searched_as_text_and_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def loki(*args: str, **_: object) -> str:
        asked.append(str(httpx.URL(f"http://x{args[-1]}").params["query"]))
        line = "login password=hunter2hunter2"
        stream = {"stream": {"service": "cartservice"}, "values": [[str(10**18), line]]}
        return json.dumps({"data": {"result": [stream]}})

    monkeypatch.setattr(cluster, "kubectl", loki)
    (row,) = cluster.logs("cartservice", 'a" or "b', 15)

    assert asked == ['{namespace="boutique", service="cartservice"} |= "a\\" or \\"b"']
    assert "hunter2" not in row["line"]


# ------------------------------------------------------------- AI provider


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Records each address and key a request went out with; the key is wrong."""
    sent: list[tuple[str, str]] = []

    def post(url: str, *, headers: dict[str, str], **_: object) -> httpx.Response:
        sent.append((url, headers["Authorization"]))
        return httpx.Response(401, text=f"bad key {headers['Authorization']}")

    monkeypatch.setattr(httpx, "post", post)
    return sent


def test_a_wrong_key_changes_nothing_and_is_not_repeated(
    kubectl: Kubectl, provider: list[tuple[str, str]]
) -> None:
    with pytest.raises(cluster.ClusterError, match="answered 401") as error:
        cluster.set_model("https://new.example/v1", "m", "new-key-123", 0)

    assert provider == [("https://new.example/v1/chat/completions", "Bearer new-key-123")]
    assert "new-key-123" not in str(error.value)
    assert not any("patch" in call for call in kubectl.calls)


def test_the_stored_key_is_never_sent_to_a_new_address(kubectl: Kubectl) -> None:
    with pytest.raises(cluster.ClusterError, match="needs its own key"):
        cluster.set_model("https://new.example/v1", "m", "", 0)
    assert not any("patch" in call for call in kubectl.calls)


def test_a_new_model_with_the_stored_key_restarts_heimdall_once(kubectl: Kubectl) -> None:
    cluster.set_model("https://old.example/v1", "better", "", 4)

    patches = [c for c in kubectl.calls if "patch" in c]
    assert [c[3] for c in patches] == ["secret", "deploy"]
    assert "better" in patches[1][-1]


def test_the_model_is_not_changed_in_the_middle_of_an_incident(kubectl: Kubectl) -> None:
    kubectl.state = {**STATE, "incidents": [{"id": "inc_9", "state": "investigating"}]}
    with pytest.raises(cluster.ClusterError, match="working on inc_9"):
        cluster.set_model("https://old.example/v1", "m", "", 0)


# ------------------------------------------------------------- simulations


def test_only_a_run_that_worked_end_to_end_makes_a_simulation_startable(work: Path) -> None:
    saved(work, 1, at="2026-12-01", alerts_ok=False)
    saved(work, 2, at="2026-12-02", baseline_restored=False)
    saved(work, 3, at="2026-12-03", grade={"reported": ["x"], "answered_unknown": True})
    with pytest.raises(simulate.SimulationError, match="no successful test run"):
        simulate.start("s03")

    saved(work, 4, at="2026-12-04")
    saved(work, 5, at="2026-12-05", correct=False)
    # A correct run is preferred over a later one that reached a wrong cause.
    assert simulate._seed(simulate.past_runs()["s03"]) == 4  # noqa: SLF001


def test_one_simulation_at_a_time_and_one_stop(page: TestClient, work: Path) -> None:
    saved(work, 4, at="2026-12-04")
    saved(work, 6, at="2026-12-04", scenario="s04")

    def post(path: str, **body: object) -> httpx.Response:
        return page.post(f"/api/{path}", json=body, headers=PAGE)

    def wait(done) -> None:
        deadline = time.monotonic() + 10
        while not done() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert done()

    assert post("simulations/s03/start").status_code == 200
    try:
        # The runner itself holds the lock, so a restarted console sees it too.
        wait(lambda: simulate.status()["log"])
        assert simulate.status()["log"] == ["['s03', '--seed', '4', '--agent']"]
        assert post("simulations/s04/start").status_code == 409
        assert post("model", base_url="https://x.example/v1", model="m").status_code == 409
    finally:
        assert post("simulations/stop").status_code == 200
    # Either still restoring or already gone: a second interrupt is never sent.
    assert post("simulations/stop").status_code == 409
    wait(lambda: not simulate.status()["running"])


def test_every_shipped_scenario_can_be_described() -> None:
    """The real catalog and saved runs, as the Simulations page shows them."""
    catalog = simulate.catalog()
    assert catalog
    assert not any("{" in c["description"] for c in catalog)
    startable = {c["id"] for c in catalog if c["seed"] is not None}
    assert startable <= {c["id"] for c in catalog if c["runs"]}

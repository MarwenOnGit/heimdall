"""The webhook log, what is written to it, and the commands the console runs."""

import hmac
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from heimdall import cli
from heimdall.api import create_app
from heimdall.core.approvals import ApprovalStore
from heimdall.core.audit import AuditLog
from heimdall.core.incidents import IncidentManager
from heimdall.core.models import ActionProposal
from heimdall.core.store import connect
from heimdall.core.webhooks import KEEP, WebhookLog
from heimdall.notify.webhook import NullNotifier, WebhookNotifier
from tests.unit.test_api import AUTH, GRAPH, TOKEN, StaticConfirmer, firing, payload

SECRET = "0123456789abcdef0123456789abcdef"  # noqa: S105
GITEA_SECRET = "gitea-signs-with-this"  # noqa: S105


class World:
    def __init__(self, db: Path, *, confirmed: bool = True, gitea: str | None = GITEA_SECRET):
        conn = connect(db)
        self.webhooks = WebhookLog(conn)
        self.manager = IncidentManager(conn, AuditLog(conn), GRAPH)
        self.approvals = ApprovalStore(conn, SECRET.encode())
        self.api = TestClient(
            create_app(
                alert_token=TOKEN,
                manager=self.manager,
                confirmer=StaticConfirmer(confirmed),
                approvals=self.approvals,
                webhooks=self.webhooks,
                gitea_secret=gitea,
            )
        )

    def push(self, body: dict, event: str = "push", secret: str = GITEA_SECRET) -> httpx.Response:
        raw = json.dumps(body).encode()
        signature = hmac.new(secret.encode(), raw, "sha256").hexdigest()
        headers = {"X-Gitea-Event": event, "X-Gitea-Signature": signature}
        return self.api.post("/webhooks/gitea", content=raw, headers=headers)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path / "db.sqlite")


PUSH = {
    "ref": "refs/heads/main",
    "after": "2ff6b4b4b0",
    "pusher": {"login": "dev-alice"},
    "commits": [
        {
            "id": "2ff6b4b4b0",
            "message": "Right-size memory, password=hunter2hunter2\n\nbody",
            "author": {"name": "Alice"},
        }
    ],
}


def test_the_log_is_newest_first_and_bounded(world: World) -> None:
    for n in range(KEEP + 5):
        world.webhooks.record("a", "b", "e", "accepted", {"n": n})

    rows = world.webhooks.recent(10_000)

    assert [r["detail"]["n"] for r in rows] == list(range(KEEP + 4, 4, -1))


def test_a_broken_log_never_stops_the_caller(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    conn.close()
    WebhookLog(conn).record("a", "b", "e", "accepted", {})  # must not raise


def test_a_signed_push_is_recorded_without_its_secrets(world: World) -> None:
    assert world.push(PUSH).status_code == 202

    (row,) = world.webhooks.recent()
    assert (row["source"], row["event"], row["outcome"]) == ("gitea", "push", "accepted")
    assert (row["detail"]["branch"], row["detail"]["by"]) == ("main", "dev-alice")
    message = row["detail"]["commits"][0]["message"]
    assert message.startswith("Right-size memory") and "hunter2" not in message
    assert world.manager.all() == []  # a push is shown to people, it opens nothing


def test_a_merged_pull_request_says_so(world: World) -> None:
    pull = {"number": 7, "title": "Fix cart", "merged": True, "base": {"ref": "main"}}
    world.push({"action": "closed", "pull_request": pull}, event="pull_request")

    detail = world.webhooks.recent()[0]["detail"]
    assert (detail["action"], detail["number"], detail["branch"]) == ("merged", 7, "main")


def test_an_unsigned_or_forged_push_is_refused(world: World) -> None:
    assert world.push(PUSH, secret="wrong").status_code == 401  # noqa: S106
    assert world.api.post("/webhooks/gitea", json=PUSH).status_code == 401
    assert world.webhooks.recent() == []


def test_other_gitea_events_are_not_recorded(world: World) -> None:
    assert world.push({}, event="issues").json() == {"status": "ignored"}
    assert world.webhooks.recent() == []


def test_without_a_secret_there_is_no_gitea_endpoint(tmp_path: Path) -> None:
    assert World(tmp_path / "db.sqlite", gitea=None).push(PUSH).status_code == 404


@pytest.mark.parametrize(
    ("confirmed", "outcome"), [(True, "accepted"), (False, "1 not confirmed by Prometheus")]
)
def test_alert_deliveries_are_recorded(tmp_path: Path, confirmed: bool, outcome: str) -> None:
    world = World(tmp_path / "db.sqlite", confirmed=confirmed)
    world.api.post("/alerts", json=payload(firing()), headers=AUTH)

    (row,) = world.webhooks.recent()
    incidents = [i.id for i in world.manager.all()]
    assert row["outcome"] == outcome
    assert row["detail"]["alerts"][0]["incident"] == (incidents[0] if confirmed else None)


def scale() -> ActionProposal:
    return ActionProposal(type="scale_deployment", namespace="boutique", name="cartservice",
                          replicas=2, justification="j", expected_effect="e")  # fmt: skip


def ask(world: World) -> tuple[str, str]:
    """A pending approval on a real incident: its id and its token."""
    world.api.post("/alerts", json=payload(firing(service="cartservice")), headers=AUTH)
    approval = world.approvals.request(world.manager.all()[0].id, scale(), "100")
    return approval.id, world.approvals.token(approval)


def outage(_: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no route to http://chat/hook-with-a-key")


def test_notifications_are_recorded_without_the_approval_token(world: World) -> None:
    approval_id, token = ask(world)
    # The same shapes the pipeline's message uses.
    text = (
        f"Details: http://h/approvals/{approval_id}?token={token}\n"
        f'To decide, POST with {{"token": "{token}", "decision": "approve"}}'
    )
    answers = [lambda _: httpx.Response(204), lambda _: httpx.Response(404), outage]
    for answer in answers:
        client = httpx.Client(transport=httpx.MockTransport(answer))
        WebhookNotifier(client, "http://chat/hook-with-a-key", world.webhooks).send("Ask", text)
    NullNotifier(world.webhooks).send("Ask", text)

    rows = [r for r in world.webhooks.recent() if r["target"] == "chat"]
    assert [r["outcome"] for r in rows] == [
        "not sent: no chat webhook configured",
        "failed: ConnectError",
        "failed: HTTP 404",
        "delivered",
    ]
    assert token not in json.dumps(rows) and "hook-with-a-key" not in json.dumps(rows)


@pytest.fixture
def in_pod(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """The commands as they run in the pod, next to the running server."""
    monkeypatch.setenv("HEIMDALL_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("HEIMDALL_APPROVAL_SECRET", SECRET)
    monkeypatch.setenv("HEIMDALL_LLM_API_KEY", "key-that-must-not-leave")

    def post(url: str, **kwargs: object) -> httpx.Response:
        kwargs.pop("timeout")
        return world.api.post(url.removeprefix("http://127.0.0.1:8000"), **kwargs)

    monkeypatch.setattr(httpx, "post", post)
    return world


def test_state_has_what_an_approver_needs_and_no_secrets(
    in_pod: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    approval_id, token = ask(in_pod)

    assert cli.main(["state", "--db", str(tmp_path / "db.sqlite")]) == 0

    out = capsys.readouterr().out
    state = json.loads(out)
    (approval,) = state["approvals"]
    assert approval["id"] == approval_id
    assert approval["proposal"]["replicas"] == 2
    assert approval["checks"]
    assert state["webhooks"][0]["source"] == "alertmanager"
    assert not any(secret in out for secret in (token, SECRET, "key-that-must-not-leave"))


def test_an_incident_as_json_has_its_alerts_and_events(
    in_pod: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ask(in_pod)
    incident = in_pod.manager.all()[0].id

    cli.main(["incident", "show", incident, "--json", "--db", str(tmp_path / "db.sqlite")])

    shown = json.loads(capsys.readouterr().out)
    assert shown["alerts"][0]["alertname"] == "HighErrorRate"
    assert "alert_received" in [e["type"] for e in shown["events"]]


def test_deciding_goes_through_the_running_server_and_prints_no_token(
    in_pod: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    approval_id, token = ask(in_pod)
    decide = ["approval", "decide", approval_id, "reject", "--db", str(tmp_path / "db.sqlite")]
    assert in_pod.approvals.pending()

    assert cli.main(decide) == 0
    first = capsys.readouterr()
    assert cli.main(decide) == 1
    second = capsys.readouterr()

    assert first.out == "rejected\n"
    assert "already rejected" in second.err
    assert token not in first.out + first.err + second.out + second.err
    assert in_pod.approvals.pending() == []

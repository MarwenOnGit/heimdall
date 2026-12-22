"""A person takes over an incident Heimdall handed to them, and closes it."""

import json
from pathlib import Path

import pytest

from heimdall import cli
from heimdall.core.actions import ActionStore
from heimdall.core.audit import AuditLog
from heimdall.core.handover import HandoverError, Handovers
from heimdall.core.incidents import IncidentManager, InvalidTransition
from heimdall.core.models import IncidentState
from heimdall.core.store import connect
from heimdall.report.postmortem import build, render_html, render_markdown
from heimdall.report.store import PostmortemStore
from heimdall.tools.dependencies import DependencyGraph
from heimdall.tools.history import HistoryTools, SearchArgs
from tests.unit.test_incidents import GRAPH_FILE, alert

S = IncidentState


class Lab:
    def __init__(self, path: Path) -> None:
        self.conn = connect(path)
        self.audit = AuditLog(self.conn)
        self.actions = ActionStore(self.conn)
        self.manager = IncidentManager(self.conn, self.audit, DependencyGraph.load(GRAPH_FILE))
        self.handovers = Handovers(self.conn, self.audit, self.manager)

    def incident(self, service: str, state: IncidentState = S.ESCALATED) -> str:
        incident = self.manager.ingest(alert("HighErrorRate", service), confirmed=True)
        assert incident is not None
        self.manager.transition(incident.id, state, reason="not sure what this is")
        return incident.id


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path / "db.sqlite")


def test_the_first_to_take_it_owns_it_and_heimdall_stops(lab: Lab, tmp_path: Path) -> None:
    incident = lab.incident("frontend")

    lab.handovers.take(incident, " Sam ")
    with pytest.raises(HandoverError, match="Sam already has this incident"):
        Lab(tmp_path / "db.sqlite").handovers.take(incident, "Alex")

    assert lab.handovers.owners()[incident]["by"] == "Sam"
    assert lab.actions.frozen()


def test_only_the_last_one_to_finish_lifts_the_freeze(lab: Lab) -> None:
    first, second = lab.incident("frontend"), lab.incident("paymentservice")
    assert first != second
    lab.handovers.take(first, "Sam")
    lab.handovers.take(second, "Alex")

    lab.handovers.resolve(first, "Sam", "restarted it")
    assert lab.actions.frozen()
    lab.handovers.resolve(second, "Alex", "rotated the key")
    assert not lab.actions.frozen()


@pytest.mark.parametrize("when", ["before", "during"])
def test_a_freeze_set_by_hand_outlives_the_incident(lab: Lab, when: str) -> None:
    incident = lab.incident("frontend")
    if when == "before":
        lab.actions.set_frozen(True)
    lab.handovers.take(incident, "Sam")
    if when == "during":
        lab.actions.set_frozen(True)

    lab.handovers.resolve(incident, "Sam", "done")

    assert lab.actions.frozen()


@pytest.mark.parametrize("state", [S.INVESTIGATING, S.RESOLVED])
def test_only_an_incident_that_was_handed_over_can_be_taken_or_closed(
    lab: Lab, state: IncidentState
) -> None:
    incident = lab.incident("frontend", state)
    for act in (
        lambda: lab.handovers.take(incident, "Sam"),
        lambda: lab.handovers.resolve(incident, "Sam", "done"),
        lambda: lab.handovers.take("inc_0", "Sam"),
    ):
        with pytest.raises(HandoverError):
            act()
    assert lab.manager.get(incident).state is state
    assert not lab.actions.frozen()


def test_a_name_and_a_note_are_required(lab: Lab) -> None:
    incident = lab.incident("frontend")
    for act in (
        lambda: lab.handovers.take(incident, "  "),
        lambda: lab.handovers.take(incident, "x" * 61),
        lambda: lab.handovers.resolve(incident, "Sam", " \n"),
    ):
        with pytest.raises(HandoverError):
            act()
    assert lab.handovers.owners() == {} and not lab.actions.frozen()


def test_heimdall_itself_can_never_close_what_it_handed_over(lab: Lab) -> None:
    incident = lab.incident("frontend")
    with pytest.raises(InvalidTransition):
        lab.manager.transition(incident, S.RESOLVED, reason="looks fine now")


def test_the_report_says_who_did_what(lab: Lab) -> None:
    incident = lab.incident("frontend")
    lab.handovers.take(incident, "Sam")
    lab.handovers.resolve(incident, "Alex", "<b>Rolled back</b>, password=hunter2hunter2")

    report = build(incident, lab.audit.events(incident))
    page, text = render_html(report), render_markdown(report)

    assert (report.state, report.owner, report.resolved_by) == (S.RESOLVED, "Sam", "Alex")
    assert report.closed_at == report.timeline[-1].time
    assert not any("take over" in item for item in report.follow_ups)
    assert "Alex" in text and "Rolled back" in text
    assert "&lt;b&gt;Rolled back" in page and "<b>Rolled" not in page
    assert "hunter2" not in page + text
    assert lab.audit.verify_chain() is None


def test_from_the_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "db.sqlite"
    monkeypatch.setenv("HEIMDALL_DB", str(db))
    incident = Lab(db).incident("frontend")

    assert cli.main(["incident", "take", incident, "--by=-Sam"]) == 0
    capsys.readouterr()
    assert cli.main(["incident", "take", incident, "--by=Alex"]) == 1
    assert capsys.readouterr().err == "-Sam already has this incident\n"
    assert cli.main(["state"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["frozen"] and state["incidents"][0]["owner"]["by"] == "-Sam"

    assert cli.main(["incident", "resolve", incident, "--by=Alex", "--note=fixed\nit"]) == 0
    capsys.readouterr()
    assert cli.main(["incident", "show", incident, "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["state"] == "resolved" and shown["owner"]["by"] == "-Sam"
    # The stored report is what searches over past incidents read.
    stored = PostmortemStore(connect(db)).get(incident)
    assert stored is not None and stored.postmortem.resolution == "fixed\nit"
    found = HistoryTools(PostmortemStore(connect(db))).search_past_incidents(
        SearchArgs(query="HighErrorRate frontend")
    )
    assert "resolved by a human: fixed" in found

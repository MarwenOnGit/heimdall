"""Command line: `heimdall serve`, `heimdall audit verify`, `heimdall incident ...`,
and the commands the web console runs in the pod (`state`, `approval decide`)."""

import argparse
import json
import sys
from pathlib import Path

from heimdall.config import Config
from heimdall.core import anchor as anchoring
from heimdall.core.actions import ActionStore
from heimdall.core.audit import AuditLog, EventType
from heimdall.core.incidents import IncidentManager
from heimdall.core.store import connect
from heimdall.tools.dependencies import DependencyGraph


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from heimdall.app import build

    heimdall = build(Config.from_env())
    if heimdall.worker is not None:
        heimdall.worker.start()
    if heimdall.revisions is not None:
        heimdall.revisions.start()
    uvicorn.run(heimdall.api, host=args.host, port=args.port, log_level="info")
    return 0


def cmd_audit_verify(args: argparse.Namespace) -> int:
    config = Config.from_env()
    log = AuditLog(connect(args.db or config.db_path))
    head = log.head()

    if args.anchors is None and not args.gitea:
        problem = log.verify_chain()
        checked = "chain only (no anchors given)"
        anchors: list[anchoring.Anchor] = []
    else:
        if args.gitea:
            from heimdall.app import gitea_anchor_publisher

            publisher = gitea_anchor_publisher(config)
            if publisher is None:
                print("Gitea is not configured (HEIMDALL_GITEA_URL / HEIMDALL_GITEA_TOKEN)")
                return 2
            anchors = publisher.read()
        else:
            anchors = anchoring.read_anchor_file(args.anchors)
        if args.public_key:
            public_key = anchoring.load_public_key(args.public_key.read_bytes())
        elif config.audit_key_path:
            public_key = anchoring.load_private_key(config.audit_key_path).public_key()
        else:
            print("a public key is needed to check anchors (--public-key)")
            return 2
        problem = anchoring.verify(log, anchors, public_key)
        checked = f"chain and {len(anchors)} anchors"

    if problem is not None:
        print(f"FAILED at seq {problem.seq}: {problem.reason}")
        return 1
    print(f"OK: {head.seq if head else 0} events, {checked}")
    return 0


def _manager(args: argparse.Namespace) -> tuple[IncidentManager, AuditLog]:
    config = Config.from_env()
    conn = connect(args.db or config.db_path)
    log = AuditLog(conn)
    return IncidentManager(conn, log, DependencyGraph.load(config.dependencies_path)), log


def cmd_incident_list(args: argparse.Namespace) -> int:
    manager, log = _manager(args)
    if args.json:
        actions = ActionStore(connect(args.db or Config.from_env().db_path))
        out = []
        for incident in manager.all():
            events = list(log.events(incident.id))
            diagnoses = [e.payload for e in events if e.event_type == "diagnosis"]
            # When each write reached the cluster, for the grader's metric check.
            executed_at: dict[tuple[str, str | None], str] = {}
            for e in events:
                if e.event_type == "action_executed" and e.payload.get("status") == "executed":
                    proposal = e.payload.get("proposal", {})
                    executed_at.setdefault(
                        (proposal.get("type"), proposal.get("name")), e.timestamp
                    )
            out.append(
                {
                    **incident.model_dump(mode="json"),
                    "result": diagnoses[-1] if diagnoses else None,
                    # What was done, for the benchmark's grader.
                    "actions": [
                        {"type": a.type, "name": a.name, "decision": a.decision,
                         "status": a.status, "executed_at": executed_at.get((a.type, a.name))}
                        for a in actions.for_incident(incident.id)
                    ],
                }
            )  # fmt: skip
        print(json.dumps(out))
        return 0
    for incident in manager.all():
        flags = " flapping" if incident.flapping else ""
        print(
            f"{incident.id}  {incident.state:<18} {incident.opened_at:%Y-%m-%d %H:%M:%S}  "
            f"{','.join(incident.services) or '-'}{flags}"
        )
    return 0


def cmd_incident_show(args: argparse.Namespace) -> int:
    manager, log = _manager(args)
    try:
        incident = manager.get(args.id)
    except KeyError:
        print(f"no incident {args.id}")
        return 1
    if args.json:
        from heimdall.agent.worker import incident_alerts
        from heimdall.core.handover import Handovers

        conn = connect(args.db or Config.from_env().db_path)
        events = [
            {"seq": e.seq, "at": e.timestamp, "actor": e.actor, "type": e.event_type,
             "payload": e.payload}
            for e in log.events(args.id)
        ]  # fmt: skip
        out = {
            **incident.model_dump(mode="json"),
            "owner": Handovers(conn, log, manager).owners().get(args.id),
            "alerts": incident_alerts(conn, args.id),
            "events": events,
        }
        print(json.dumps(out))
        return 0
    print(f"{incident.id}  state={incident.state}  services={','.join(incident.services) or '-'}")
    for action in ActionStore(connect(args.db or Config.from_env().db_path)).for_incident(args.id):
        target = f" {action.name}" if action.name else ""
        print(f"  action {action.type}{target}: {action.decision} -> {action.status}")
    for event in log.events(incident.id):
        detail = ", ".join(
            f"{k}={v}" for k, v in event.payload.items() if not isinstance(v, dict | list)
        )
        print(f"  {event.seq:>5}  {event.timestamp[:19]}  {event.event_type:<18} {detail}")
    return 0


def cmd_incident_handover(args: argparse.Namespace) -> int:
    """Take over an incident Heimdall handed to a human, or close it."""
    from heimdall.core.handover import HandoverError, Handovers
    from heimdall.report.store import PostmortemStore, PostmortemWriter

    config = Config.from_env()
    conn = connect(args.db or config.db_path)
    log = AuditLog(conn)
    # Closing rewrites the stored report, now with what the person did.
    log.subscribe(PostmortemWriter(log, PostmortemStore(conn)).on_event)
    manager = IncidentManager(conn, log, DependencyGraph.load(config.dependencies_path))
    handovers = Handovers(conn, log, manager)
    try:
        if args.note is None:
            handovers.take(args.id, args.by)
        else:
            handovers.resolve(args.id, args.by, args.note)
    except HandoverError as e:
        print(e, file=sys.stderr)
        return 1
    print("taken" if args.note is None else "resolved")
    return 0


def cmd_incident_postmortem(args: argparse.Namespace) -> int:
    """Build the report from the audit log, now. Nothing stored is trusted."""
    from heimdall.report.postmortem import build, render_html, render_markdown

    _, log = _manager(args)
    try:
        postmortem = build(args.id, log.events(args.id))
    except KeyError:
        print(f"no incident {args.id}")
        return 1
    text = render_html(postmortem) if args.html else render_markdown(postmortem)
    if args.out:
        args.out.write_text(text)
        print(f"wrote {args.out}")
    else:
        print(text, end="")
    return 0


def cmd_state(args: argparse.Namespace) -> int:
    """Everything the console's front page needs, as one JSON document. No
    tokens or keys are in it."""
    from heimdall.agent.pipeline import describe
    from heimdall.core.approvals import ApprovalStore
    from heimdall.core.handover import Handovers
    from heimdall.core.webhooks import WebhookLog
    from heimdall.executor.verifier import recovery_checks

    config = Config.from_env()
    manager, log = _manager(args)
    conn = connect(args.db or config.db_path)
    owners = Handovers(conn, log, manager).owners()
    # Listing needs no secret; only checking or making a token does.
    pending = ApprovalStore(conn, bytes(16)).pending()
    out = {
        "mode": config.mode,
        "frozen": ActionStore(conn).frozen(),
        "approve_every_fix": config.approve_every_fix,
        "namespaces": sorted(config.namespaces),
        "llm": {
            "provider": config.llm_provider,
            "model": config.llm_model,
            "base_url": config.llm_base_url,
            "min_interval_seconds": config.llm_min_interval_seconds,
        },
        "receives": {"gitea": config.gitea_webhook_secret is not None},
        "sends": {"chat": config.webhook_url is not None},
        "incidents": [
            {**i.model_dump(mode="json"), "owner": owners.get(i.id)}
            for i in manager.all()[-args.limit :]
        ],
        "approvals": [
            {
                "id": a.id,
                "incident_id": a.incident_id,
                "expires_at": a.expires_at.isoformat(),
                "action": describe(a.proposal),
                "proposal": a.proposal.model_dump(mode="json", exclude_none=True),
                # What must hold afterwards for the action to be kept.
                "checks": [
                    c.description for c in recovery_checks(a.proposal, manager.get(a.incident_id))
                ],
            }
            for a in pending
        ],
        "webhooks": WebhookLog(conn).recent(args.limit),
    }
    print(json.dumps(out))
    return 0


def cmd_approval_decide(args: argparse.Namespace) -> int:
    """Approve or reject, through the running server's own approval endpoint,
    so the plan is resumed there. The token is made here and never printed:
    whoever can run this in the pod can already read the secret behind it."""
    import httpx

    from heimdall.core.approvals import ApprovalStore

    config = Config.from_env()
    if not config.approval_secret:
        print("approvals are not configured (HEIMDALL_APPROVAL_SECRET)", file=sys.stderr)
        return 2
    store = ApprovalStore(connect(args.db or config.db_path), config.approval_secret.encode())
    approval = store.get(args.id)
    if approval is None:
        print(f"no approval {args.id}", file=sys.stderr)
        return 1
    try:
        response = httpx.post(
            f"{args.server}/approvals/{approval.id}",
            json={"token": store.token(approval), "decision": args.decision},
            timeout=15,
        )
        body = response.json()
    except (httpx.HTTPError, ValueError) as e:
        print(f"Heimdall did not answer: {e}", file=sys.stderr)
        return 1
    if not response.is_success:
        print(body.get("detail"), file=sys.stderr)
        return 1
    print(body["status"])
    return 0


def cmd_label(args: argparse.Namespace) -> int:
    """Say which benchmark scenario is running, so reports about it are kept
    out of searches during other runs of the same scenario."""
    from heimdall.report.store import PostmortemStore, RunLabel

    store = PostmortemStore(connect(args.db or Config.from_env().db_path))
    if args.clear:
        store.set_label(RunLabel())
    elif args.scenario:
        store.set_label(RunLabel(args.scenario, args.set))
    label = store.label()
    print(f"scenario={label.scenario or '-'} set={label.scenario_set or '-'}")
    return 0


def cmd_freeze(args: argparse.Namespace) -> int:
    """The kill switch. It is read before every action, so it takes effect
    immediately, with no restart."""
    config = Config.from_env()
    conn = connect(args.db or config.db_path)
    ActionStore(conn).set_frozen(args.frozen)
    AuditLog(conn).append(EventType.FREEZE, {"frozen": args.frozen}, actor="operator")
    print("frozen: Heimdall will take no actions" if args.frozen else "unfrozen")
    return 0


def cmd_incident_investigate(args: argparse.Namespace) -> int:
    """Investigate one incident now, in the foreground, and print the result."""
    from heimdall.agent.setup import build_investigator, build_llm
    from heimdall.agent.worker import investigate_incident
    from heimdall.report.store import PostmortemStore, PostmortemWriter

    config = Config.from_env()
    conn = connect(args.db or config.db_path)
    log = AuditLog(conn)
    manager = IncidentManager(conn, log, DependencyGraph.load(config.dependencies_path))
    log.subscribe(PostmortemWriter(log, PostmortemStore(conn)).on_event)
    llm = build_llm(config)
    if llm is None:
        print("no LLM configured (HEIMDALL_LLM_PROVIDER)")
        return 2
    try:
        incident = manager.get(args.id)
    except KeyError:
        print(f"no incident {args.id}")
        return 1
    run = investigate_incident(
        incident, manager, build_investigator(config, log, llm, PostmortemStore(conn)), conn
    )
    print(run.diagnosis.model_dump_json(indent=2))
    print(
        f"\n{run.stopped_because}: {run.tool_calls} tool calls, {run.llm_calls} LLM calls, "
        f"{run.prompt_tokens + run.completion_tokens} tokens, {run.seconds}s, "
        f"{run.rejections} rejected drafts"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="heimdall")
    commands = parser.add_subparsers(required=True)

    serve = commands.add_parser("serve", help="run the API server")
    serve.add_argument("--host", default="0.0.0.0")  # noqa: S104 - runs in a container
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=cmd_serve)

    audit = commands.add_parser("audit").add_subparsers(required=True)
    verify = audit.add_parser("verify", help="check the audit chain and its anchors")
    verify.add_argument("--db", type=Path)
    verify.add_argument("--anchors", type=Path, help="anchor file (JSON Lines)")
    verify.add_argument("--gitea", action="store_true", help="read anchors from the Gitea repo")
    verify.add_argument("--public-key", type=Path, help="PEM file; default: derived from the key")
    verify.set_defaults(func=cmd_audit_verify)

    for name, frozen in (("freeze", True), ("unfreeze", False)):
        switch = commands.add_parser(name, help="stop or resume all actions")
        switch.add_argument("--db", type=Path)
        switch.set_defaults(func=cmd_freeze, frozen=frozen)

    incident = commands.add_parser("incident").add_subparsers(required=True)
    listing = incident.add_parser("list")
    listing.add_argument("--db", type=Path)
    listing.add_argument("--json", action="store_true", help="include each diagnosis")
    listing.set_defaults(func=cmd_incident_list)
    show = incident.add_parser("show")
    show.add_argument("id")
    show.add_argument("--db", type=Path)
    show.add_argument("--json", action="store_true", help="with alerts and full audit events")
    show.set_defaults(func=cmd_incident_show)

    take = incident.add_parser("take", help="take over an incident; freezes Heimdall")
    resolve = incident.add_parser("resolve", help="close an incident that was handed over")
    for command in (take, resolve):
        command.add_argument("id")
        command.add_argument("--by", required=True, help="your name")
        command.add_argument("--db", type=Path)
        command.set_defaults(func=cmd_incident_handover, note=None)
    resolve.add_argument("--note", required=True, help="what you did; goes into the report")

    postmortem = incident.add_parser("postmortem", help="print the report for an incident")
    postmortem.add_argument("id")
    postmortem.add_argument("--db", type=Path)
    postmortem.add_argument("--html", action="store_true", help="HTML instead of Markdown")
    postmortem.add_argument("--out", type=Path, help="write to a file")
    postmortem.set_defaults(func=cmd_incident_postmortem)

    state = commands.add_parser("state", help="mode, incidents, approvals and webhooks as JSON")
    state.add_argument("--db", type=Path)
    state.add_argument("--limit", type=int, default=100)
    state.set_defaults(func=cmd_state)

    approval = commands.add_parser("approval").add_subparsers(required=True)
    decide = approval.add_parser("decide", help="approve or reject a pending action")
    decide.add_argument("id")
    decide.add_argument("decision", choices=["approve", "reject"])
    decide.add_argument("--db", type=Path)
    decide.add_argument("--server", default="http://127.0.0.1:8000")
    decide.set_defaults(func=cmd_approval_decide)

    label = commands.add_parser("label", help="show or set the benchmark run label")
    label.add_argument("--db", type=Path)
    label.add_argument("--scenario", help="scenario id, e.g. s04")
    label.add_argument("--set", default="dev", choices=["dev", "holdout"])
    label.add_argument("--clear", action="store_true")
    label.set_defaults(func=cmd_label)

    investigate = incident.add_parser("investigate")
    investigate.add_argument("id")
    investigate.add_argument("--db", type=Path)
    investigate.set_defaults(func=cmd_incident_investigate)

    args = parser.parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())

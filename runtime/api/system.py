"""ランタイム全体の状態と操作、ジョブ、AI の候補と利用枠、パートナー、別のホスト。"""
import base64
import errno
import os
from dataclasses import asdict
from typing import cast

from runtime import Control, platform
from runtime.adaptors import capabilities, signed_out
from runtime.conversations.manager import Conversations
from runtime.handover import CONTEXT
from runtime.shape import rename
from runtime.work import UNLIMITED
from .base import Error, Guest, Sender
from .spec import BASE, GAP, OPENAPI, VERSION
from .tasks import summary, task_detail
from .validation import parse_offset, template


def _config(calls: Conversations) -> dict[str, object]:
    """有効値。上限は最後に読めた設定ファイルの値で、統括の起動と交代は組み込みの値を返す。上限の未設定は null にする。"""
    limits = calls.setup.limits
    return {
        "worker_limit": None if limits == UNLIMITED else limits.workers,
        "failure": calls.failure or None,
        "commands_failure": "\n".join(calls.commands.failures) or None,
        "handover": {"context": CONTEXT},
        "supervisor": {"auto_start": True, "auto_resume": True},
    }


def overview(control: Control, after: int | None) -> object:
    """今の状態の全体か、after の後に変わった会話とタスク。

    番号を決めてから状態を読む。読む間に変わった分は、新しい値で入っていても、次の要求でもう一度返る。
    """
    calls, events = control.conversations, control.events
    calls.reap()
    event, changed = events.changed(after, GAP)
    supervisor, conversations, tasks = calls.overview(changed)
    return {
        "instance": control.instance, "event_id": event, "whole": changed is None,
        "restarting": control.restarting, "restarting_at": control.restarting_at, "supervisor": supervisor,
        "jobs": control.jobs.current(), "conversations": conversations,
        "partners": calls.partners.rows(), "partners_failure": calls.partners.failure, "requests": control.requests.listing(), "pc_revision": control.pc.revision, "user": control.user.listing(),
        "tasks": [{**task_detail(t), "active_at": events.trace(t.number).at} for t in tasks],
    }


def _described(query: str) -> object:
    """定義全体は AI が読むには長いので、path で 1 経路に絞れる。{id} のままでも実際の番号でもよい。"""
    if not query:
        return OPENAPI
    name, _, path = query.partition("=")
    if name != "path":
        raise Error(400, "経路を絞るには path を使ってください（例 GET /openapi.json?path=/tasks）")
    known = cast(dict[str, object], OPENAPI["paths"])
    route = path if path in known else template(BASE + path)[0]
    return {**OPENAPI, "paths": {route: known[route]}}


def handle(control: Control, operation: str, query: str = "") -> object:
    calls = control.conversations
    if operation == "openapi":
        return _described(query)
    if operation == "health":
        return {"ok": True}
    if operation == "version":
        return {"api": VERSION, "system": None}
    if operation == "hostMetrics":
        return platform.metrics()
    if operation == "userIcon":
        return control.user.icon()
    if operation == "restart":
        control.restart()
        return {"restarting": True}
    if operation == "stop":
        if not control.stop():
            raise Error(409, "実行中のコマンドがあります")
        return {"stopping": True}
    if operation == "projects":
        return {"items": list(calls.setup.projects)}
    if operation == "capabilities":
        return {"items": [{**rename(asdict(able), {"images": "accepts_images"}), "tools": sorted(able.tools), "provider": name, "http": (http := calls.startable(name, able)),
                           "logged_in": http and not signed_out(name)} for name, able in capabilities().items()]}
    conversations, supervisor, tasks = calls.state()
    if operation == "supervisor":
        return supervisor
    assert operation == "status"
    return {
        "pid": os.getpid(), "instance": control.instance, "restarting": control.restarting,
        "conversations": conversations, "supervisor": supervisor,
        "tasks": [summary(t) for t in tasks],
        "job_ids": [j.number for j in control.jobs.running()],
        "config": _config(calls),
    }


def handle_job(control: Control, operation: str, number: int, query: str) -> object:
    jobs = control.jobs
    if operation == "output":
        offset = parse_offset(query)
        try:
            out = jobs.output(number, offset)
        except OSError as error:
            if error.errno != errno.EINVAL:
                raise
            raise Error(400, "出力を読み取れない位置です") from None
        return {
            "job_id": number, "returncode": out.returncode, "more": out.more,
            "data": base64.b64encode(out.data).decode(), "next_offset": offset + len(out.data),
        }
    if operation == "stopJob":
        return {"id": number, "returncode": jobs.stop(number)}
    return jobs.detail(number)


def handle_catalog(control: Control, operation: str, body: dict[str, object]) -> object:
    source = control.quotas if operation in ("limits", "checkLimits") else control.conversations.catalog
    if operation in ("models", "limits"):
        return {"items": source.listing()}
    return source.check(cast(str, body["provider"]), refresh=body.get("refresh") is True)


def handle_partner(control: Control, operation: str, identifier: str) -> object:
    partners = control.conversations.partners
    if operation == "partners":
        return {"partners_failure": partners.failure, "items": partners.rows()}
    if operation == "icon":
        return partners.icon(identifier)
    return partners.renew(identifier)


def handle_peer(control: Control, operation: str, identifier: str, sender: Sender | None) -> object:
    if operation == "peers":
        return control.peers.listing()
    if operation == "peerRequests":
        return {"items": control.peers.requests()}
    if operation == "peerRequest":
        return control.peers.request(identifier)
    assert not isinstance(sender, Guest)
    return control.peers.cancel(sender, identifier)

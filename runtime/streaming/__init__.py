"""配信。手元が管理する配信（manager.py）と、手元の拡張と操作プログラムへの受け口（agent.py）を、別のホストとの通信（runtime/peers/streaming.py）につなぐ。

どのホストも、管理する側にも、取得・合成する側にもなれる。手元どうしなら、通信を通さずに直接渡す。
"""
from collections.abc import Callable
from pathlib import Path
from threading import RLock, Thread
from typing import TYPE_CHECKING, Any

from runtime.owners import Owner
from runtime.peers.relay import Failed

from .agent import Agent, Feature
from .history import Archive, Untaken, sweep
from .manager import Asker, Manager, Parts
from .settings import CHROME, COMPUTER_USE
from .texts import LATE

if TYPE_CHECKING:
    from runtime.chrome import Chrome
    from runtime.computer_use import ComputerUse
    from runtime.conversations.manager import Conversations
    from runtime.events import Events
    from runtime.peers.media import Media
    from runtime.peers.streaming import Streaming as Channel
    from runtime.requests import Requests

_DOWN = {"starting": "disconnected", "failed": "disconnected", "unavailable": "outdated", "unassigned": "unaccepted"}  # 操作プログラムが使えない状態と、配信での理由
_SETTLE = 8  # 1 コマを描く前に、want を渡し終えるのを待つ秒数。頼んだ側が待つ時間（peers/streaming.py の _PICTURE）より短くする。
_NEEDS = {"permission": "read", "icon": "stream"}  # 許可待ちの理由と、台帳での needs


def _named(want: dict[str, Any], name: Callable[[Asker], dict[str, str]]) -> dict[str, Any]:
    """頼んだ会話（asker）を、許可の確認に使う形に直す。"""
    return {**want, "sources": [{**{key: value for key, value in each.items() if key != "asker"}, **name(Asker(**each["asker"]))} for each in want["sources"]]}


class _Tabs:
    """拡張"""

    def __init__(self, chrome: "Chrome") -> None:
        self._chrome = chrome

    def down(self, manager: str) -> str:
        return self._chrome.streamable()

    def send(self, manager: str, want: dict[str, Any]) -> None:
        def name(asker: Asker) -> dict[str, str]:
            owner = Owner(manager, asker.conversation, asker.link)
            return {"owner": str(owner), "who": owner.names(asker.role, asker.title)["who"]}

        self._chrome.tell({"stream": {"from": manager, "want": _named(want, name)}})


class _Program:
    """操作プログラム"""

    def __init__(self, program: "ComputerUse") -> None:
        self._program = program
        self._known = set[str]()  # 前に渡した want のソース

    def down(self, manager: str) -> str:
        state = self._program.barred(manager)
        return _DOWN.get(state, state)

    def send(self, manager: str, want: dict[str, Any]) -> None:
        from runtime.api.base import Driver
        from runtime.api.computer_use import who

        def name(asker: Asker) -> dict[str, str]:
            return {"owner": str(Owner(manager, asker.conversation, asker.link)), "who": who(Driver(manager, asker.conversation, asker.role, asker.link, asker.title))}

        for each in want["sources"]:
            if manager and each["type"] == COMPUTER_USE and each["key"] not in self._known:  # 動いている会話と分かるまで、確認待ちを消させない。
                self._program.welcome(Owner(manager, each["asker"]["conversation"], each["asker"]["link"]))
        self._known = {each["key"] for each in want["sources"]}
        self._program.tell({"stream": {"from": manager, "want": _named(want, name)}})


class Streaming:
    def __init__(self, name: str, chrome: "Chrome", program: "ComputerUse", requests: "Requests", channel: "Channel | None", media: "Media | None",
                 events: "Events", calls: "Conversations") -> None:
        """name は、このホストの名前。channel と media は、別のホストとの通信。設定がなければ None"""
        self._name, self._channel = name, channel
        self._passing = RLock()  # 手元どうしで渡すとき、古い方が後から届かないようにする。
        features = dict[str, Feature]({CHROME: _Tabs(chrome), COMPUTER_USE: _Program(program)})
        known = {each.id: each for each in calls.every()}

        def entitled(asker: Asker, kind: str) -> bool:
            """会話が終わっていてもよい。動いている間も、頼んだ会話が終わっただけでは止めない。"""
            found = known.get(asker.conversation)
            return found is not None and found.link == asker.link and (kind != COMPUTER_USE or calls.commands.computer_use(found.role, found.number))

        self.manager = Manager(lambda host: "" if host == name else channel.reach(host) if channel else "peer", events, entitled)
        self._agent = Agent(features, lambda manager: not manager or channel is not None and channel.linked(manager))
        self.manager.changed, self._agent.changed = self._ordered, self._reported
        self.manager.waiting = lambda key, host, feature, reason, target, asker: requests.expect(
            key, asker.conversation, feature, "" if host == name else host, target, _NEEDS[reason])
        for feature, source in ((CHROME, chrome), (COMPUTER_USE, program)):
            source.streamed = self._hear(feature)

        def draw(manager: str, stream: str) -> dict[str, Any]:
            if not self._agent.settle(manager, COMPUTER_USE, _SETTLE):
                raise Failed(504, LATE)
            return program.frame(manager, stream)

        self.manager.picture = lambda host, stream: draw("", stream) if host == name or channel is None else channel.fetch(host, stream)

        def take(manager: str, operation: str, arguments: dict[str, Any], seconds: float) -> dict[str, Any]:
            if not self._agent.settle(manager, COMPUTER_USE, min(_SETTLE, seconds)):
                raise Untaken("late")
            return program.history(manager, operation, arguments, seconds)

        self.archive = Archive(self.manager)
        self.archive.ask = lambda host, operation, arguments, seconds: (
            take("", operation, arguments, seconds) if host == name or media is None else media.ask(host, operation, arguments, seconds))
        if media is not None:
            media.take = take
        if channel is not None:
            channel.manager, channel.agent, channel.picture = self.manager, self._agent, draw

    def start(self, workspaces: Path) -> None:
        """workspaces は、会話の作業場所をまとめるフォルダ"""
        self._agent.start()
        self._ordered(self._name)  # 前の起動から戻した分。別のホストには、つながったときに届く。
        Thread(target=sweep, args=(workspaces,), daemon=True).start()

    def close(self) -> None:
        self.manager.close()
        self._agent.close()

    def _hear(self, feature: str) -> Callable[[dict[str, Any] | None], None]:
        """found が None なら、接続の状態が変わった。"""
        def hear(found: dict[str, Any] | None) -> None:
            if found is None:
                self._agent.moved(feature)
            else:
                self._agent.heard(feature, found["from"], found["have"])

        return hear

    def _ordered(self, host: str) -> None:
        """管理する配信の want が変わった。"""
        if host == self._name:
            with self._passing:
                self._agent.accept("", self.manager.wants(host))
        elif self._channel is not None:
            self._channel.ordered(host)

    def _reported(self, manager: str) -> None:
        """手元の have が変わった。"""
        if not manager:
            with self._passing:
                self.manager.receive(self._name, self._agent.haves(""))
        elif self._channel is not None:
            self._channel.reported(manager)


__all__ = ["Asker", "Parts", "Streaming"]

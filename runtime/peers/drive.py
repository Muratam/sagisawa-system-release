"""チャットとパートナーのコマンドが、つないだ別のホストのアプリを操作する要求の中継。設定した相手のすべてと、双方向に使う。

送る側のランタイムが、接続元のプロセスから決めた会話を添える。受ける側は、ホストの名前を認証済みの接続から、役割を会話 ID の種類から決め、
その種類の経路（/chrome/ など）だけを通す。持ち主はホストの名前を含むので、番号が同じでも手元の会話とは別になる。
種類ごとの違いは chrome.py と computer_use.py に書く。
"""
import json
import re
from base64 import b64decode, b64encode
from math import inf
from time import monotonic
from typing import TYPE_CHECKING, cast

from runtime.owners import DRIVERS
from .link import Frame
from .relay import BODY, Failed, Relay, Work
from .remote import Remote
from .settings import Settings

if TYPE_CHECKING:
    from runtime.api.base import Driver

_ALL = 50  # 相手の確認も含めて待つ秒数。相手が拡張や操作プログラムを待つ時間より長く、runtime_api の 60 秒より短くする。


class Drive(Relay):
    """name は電文の種類、place は通す経路の先頭の段。"""
    place = ""
    refusal = "{peer} が混み合っているか、要求の形式が正しくないため、操作しませんでした"
    unsent = 503
    old = ""  # 相手の版が古く、操作していないときの文。{peer} は相手の名前
    unsure = ""  # 結果が分からないときに添える文
    roles = list[str]()  # 接続の状態（status）に roles を書かない相手が受け付ける役割

    def __init__(self, settings: Settings, remote: Remote) -> None:
        super().__init__(settings)
        self._remote = remote
        self._able = dict[str, list[str]]()  # 今の接続で確かめた、相手が操作を受け付ける役割

    def met(self, peer: str, connected: bool) -> None:
        self._able.pop(peer, None)
        super().met(peer, connected)

    def ask(self, peer: str, method: str, target: str, instance: str, body: bytes, driver: "Driver", due: float = inf, act: int = 0,
            request: str = "") -> tuple[int, bytes]:
        """driver は、ランタイムが確かめた手元の会話。応答まで戻らないので、操作ループの外で呼ぶ。due は待つ期限（monotonic）、act は手元の履歴の番号、
        request はユーザーに尋ねるときの番号（runtime/requests.py の asking）。

        Failed の状態コードが 502 と 504 なら、相手が操作したか分からない。ほかなら、していない。
        """
        if len(body) > BODY:
            raise Failed(413, f"別のホストに送る本文は {BODY >> 10} KiB までです")
        due = min(due, monotonic() + _ALL)
        self._check(peer, driver.role, due)
        call = self.begin(peer, method, due=due, target=target, instance=instance, body=b64encode(body).decode(),
                          conversation=driver.conversation, link=driver.link, title=driver.title, act=str(act), request=request)
        try:
            return self.wait(call)
        except Failed as error:
            if error.code not in (502, 504):
                raise
            raise Failed(error.code, f"{error}。{self.unsure}") from None

    def _check(self, peer: str, role: str, due: float) -> None:
        """古い版は、知らない種類の電文が届くと接続ごと切る。統括の通信も巻き込むので、送る前に、同じ版で加わった読み取りで確かめる。"""
        if (roles := self._able.get(peer)) is None:
            roles = self._able[peer] = self._ask_roles(peer, due)
        if role not in roles:
            raise Failed(503, self.old.format(peer=peer))

    def _ask_roles(self, peer: str, due: float) -> list[str]:
        try:
            code, data = self._remote.wait(self._remote.read(peer, f"/api/v1/{self.place}/status", "", None, due=due))
        except Failed as error:
            raise Failed(503 if error.code in (502, 504) else error.code, str(error)) from None  # まだ何も操作していない。
        if code != 200:
            raise Failed(503, self.old.format(peer=peer))
        return cast(list[str], json.loads(data).get("roles", self.roles))

    def _read(self, peer: str, frame: Frame) -> Work | None:
        from runtime.api.base import Driver
        from runtime.api.routes import visited

        values = [frame.get(name) for name in ("method", "target", "instance", "body", "conversation", "link", "title")]
        if not all(isinstance(value, str) for value in values):
            return None
        method, target, instance, body, conversation, link, title = cast(list[str], values)
        if not target.startswith(f"/api/v1/{self.place}/"):
            return None
        act, request = frame.get("act", "0"), frame.get("request", "")  # 送らない版がある。
        try:
            data = b64decode(body, validate=True)
            number = int(act) if isinstance(act, str) else 0
        except ValueError:
            return None
        if not isinstance(request, str) or not re.fullmatch("([0-9a-f]{32})?", request):
            return None
        # 電文にホストや役割の名前があっても使わない。
        driver = next((each for role in DRIVERS if (each := Driver(peer, conversation, role, link, title, number, request)).valid()), None)
        return (lambda control: visited(control, method, target, instance, driver, data)) if driver else None

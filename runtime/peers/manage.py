"""link の操作。別のホストとの接続の状態・診断・on と off、共有鍵を作る・受け取る・替える操作。

鍵の値は、引数で受けず、画面・例外の文に出さない。相手のホストへ運ぶ方法は決めず、標準入力で受け取る。
"""
import argparse
import json
import os
import secrets
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from runtime import PERSONAL, operate, platform, request
from runtime.client import ADDRESS, NotRunning, call
from runtime.config import Config, load

from .auth import check_folder, decode_key, read_key, write_key
from .desk import describe
from .link import AWAY, explain
from .probe import examine
from .settings import Peer, Settings, locate

_WAIT = 180  # --wait で、つながるのを待つ秒数
_SWAP = 30  # 鍵を替えてから、前の鍵の接続が切れているはずの秒数。ランタイムは 20 秒ごとに鍵を読み直す。
_MISSING = "ランタイムが、今の [link] の設定で動いていません。restart で反映してください"
_USAGE = """\
操作:
  status  相手ごとの接続状態、保留中の依頼数、通信障害の理由を表示する
  check   設定・鍵・接続・入口を診断する。何も変えない
  on      手動で止めた接続を再開する（ユーザーと統括だけ）
  off     接続を止める。再起動後も on にするまでつながらない（ユーザーと統括だけ）
  init    共有鍵を作る。すでにある鍵はそのまま使う（ユーザーだけ）
  join    相手が作った鍵を標準入力から受け取る（ユーザーだけ）
  renew   鍵を作り直す。その鍵を使うすべての相手に影響する（ユーザーだけ）

相手を省くと、status と check はすべての相手を調べます。
on と off は相手が 1 台、init・join・renew は鍵が 1 種類のときに相手を省けます。
手順は docs/peers.md。
終了コード: 0 成功、1 失敗または要確認、2 引数の誤り"""


def _choose(settings: Settings, name: str | None) -> list[Peer]:
    """name の相手。省けば、設定にある全部"""
    if name is None:
        return list(settings.peers.values())
    if name not in settings.peers:
        raise OSError(f"設定の link.peers にない相手です。あるのは: {'・'.join(settings.peers)}")
    return [settings.peers[name]]


def _sharing(settings: Settings, name: str | None) -> list[Peer]:
    """name と同じ鍵を使う相手の全部。名前は、鍵が 1 種類なら省ける。"""
    if name is None and len({peer.key for peer in settings.peers.values()}) > 1:
        raise OSError(f"相手ごとに鍵が違います。相手を指定してください: {'・'.join(settings.peers)}")
    key = _choose(settings, name)[0].key
    return [peer for peer in settings.peers.values() if peer.key == key]


def _names(peers: list[Peer]) -> str:
    return "・".join(peer.name for peer in peers)


def _personal(config: Config) -> None:
    """会話のコマンドを断る。環境変数を外したものも、動いているランタイムが接続元から見分ける。

    端末の有無では決めない。ユーザーが root での作業中に、runuser などで呼ぶことがある。
    """
    if ADDRESS in os.environ:
        raise OSError(PERSONAL)
    if not platform.owned(config.place.data):
        raise OSError("ランタイムの OS ユーザーで実行してください。ほかの OS ユーザーで作った鍵は、ランタイムが使えません")
    try:
        reply = request(config.place.control, "personal")
    except NotRunning:
        return  # 会話も動いていない。
    if not (found := json.loads(reply))["ok"]:
        raise OSError(found["text"])


def _usable(work: Callable[[], object]) -> str:
    """鍵かフォルダを使えない理由。使えれば空。"""
    try:
        work()
    except OSError as error:
        return "まだありません" if isinstance(error, FileNotFoundError) else explain(error)
    return ""


def _store(peers: list[Peer], key: bytes) -> None:
    try:
        write_key(peers[0].key, key)
    except OSError as error:
        raise OSError(f"鍵を置けません。{explain(error)}。前の鍵があれば、そのまま残っています") from None


def _carry(settings: Settings, peers: list[Peer], link: str) -> str:
    return (f"次にすること:\n"
            f"  1. このファイルを、値を画面や会話に出さない方法で {_names(peers)} へ運ぶ: {peers[0].key}\n"
            f"  2. 運んだ先のそれぞれで、標準入力から受け取る: {link} join {settings.name} < <運んだファイル>\n"
            f"  3. 運ぶのに使った写しを消し、どちらかで確かめる: {link} check --wait")


def _init(settings: Settings, peers: list[Peer], link: str) -> int:
    key = peers[0].key
    if os.path.lexists(key):
        if why := _usable(lambda: read_key(key)):
            raise OSError(f"鍵のファイルはありますが、使えません（{why}）。替えずに止めました。作り直すなら renew")
        print(f"{_names(peers)} との鍵はもうあります。替えていません（作り直すなら renew）")
        return 0
    _store(peers, secrets.token_bytes(32))
    print(f"{_names(peers)} との鍵を作りました。値は出しません\n{_carry(settings, peers, link)}")
    return 0


def _join(peers: list[Peer], link: str) -> int:
    if sys.stdin.isatty():  # 打った値が画面に残る。
        raise OSError("鍵は、パイプなどの標準入力で渡してください")
    data = sys.stdin.buffer.read(4096)
    if (key := decode_key(data)) is None:
        raise OSError("受け取った鍵の形が違います。鍵は変えていません" if data.strip() else "受け取った鍵が空です。鍵は変えていません")
    try:
        same = read_key(peers[0].key) == key
    except OSError:
        same = False
    if same:
        print(f"{_names(peers)} との同じ鍵がもうあります。替えていません")
    else:
        _store(peers, key)
        print(f"{_names(peers)} との鍵を置きました。値は出しません。再起動は要りません（両側が on なら 1 分ほどでつながります）")
    print(f"運ぶのに使った写しは消してください。確かめるには: {link} check --wait")
    return 0


def _renew(settings: Settings, peers: list[Peer], link: str) -> int:
    _store(peers, secrets.token_bytes(32))
    print(f"鍵を作り直しました。値は出しません。この鍵を使う相手: {_names(peers)}\n"
          f"今の接続は 20 秒ほどで切れます。新しい鍵を受け取った相手から、またつながります。どちらも再起動は要りません\n{_carry(settings, peers, link)}")
    return 0


def _switch(config: Config, peers: list[Peer], word: str, link: str) -> int:
    """word は on か off"""
    done = operate(config.place.control, " ".join((word, *(peer.name for peer in peers))))
    if not done.ok:
        raise OSError(done.text)
    print(f"{_names(peers)} との接続を {word} にしました。" + (
        "on にするまで、どちらからもつながりません。送信待ちの依頼は残ります" if word == "off"
        else f"相手も on なら、1 分ほどでつながります。確かめるには: {link} check --wait"))
    return 0


def _listing(config: Config) -> dict[str, Any]:
    code, answer = call(config.place.api, "GET", "/peers")
    if code != 200:
        raise OSError(f"ランタイムから状態を読めません（{code}）")
    found: dict[str, Any] = json.loads(answer)
    return found


def _status(config: Config, chosen: list[Peer]) -> int:
    listing = _listing(config)
    names = {peer.name for peer in chosen}
    lines = describe({**listing, "items": [peer for peer in listing["items"] if peer["name"] in names]})
    lines += [f"{name}: {_MISSING}" for name in sorted(names - {peer["name"] for peer in listing["items"]})]
    print("\n".join(lines))
    return 0


def _connection(peer: Peer, listing: dict[str, Any], link: str) -> tuple[str, str, bool]:
    """つながっていれば「ok」、待てばよければ「--」、直すものがあれば「NG」と、その様子。最後は、待っても変わらないか。"""
    found = next((each for each in listing["items"] if each["name"] == peer.name), None)
    if listing["failure"] or found is None:
        return "NG", listing["failure"] or _MISSING, False
    if found["off"] == "self":
        return "--", f"off にしています。つなぐには: {link} on {peer.name}", True
    if found["off"]:
        return "--", "相手が off にしています", False
    if found["connected"]:
        replaced = peer.key.stat().st_mtime if peer.key.exists() else 0
        if datetime.fromisoformat(found["connected_at"]).timestamp() < replaced and time.time() < replaced + _SWAP:
            return "--", "鍵を替える前からの接続です。鍵が違えば 20 秒ほどで切れます", False
        return "ok", "", True
    if peer.host:
        return "NG", found["failure"] or "切断。つなぎ直すのを待っています", False
    if found["failure"] and found["failure"] not in AWAY:
        return "NG", found["failure"], False
    return "--", "切断。相手がつないでくるのを待っています", False


def _check(config: Config, settings: Settings, chosen: list[Peer], url: str | None, wait: bool, link: str) -> int:
    bad = False

    def show(mark: str, label: str, why: str = "") -> None:
        nonlocal bad
        bad |= mark == "NG"
        print(f"{mark}  {label}" + (f": {why}" if why else ""), flush=True)

    def judge(label: str, why: str) -> None:
        show("NG" if why else "ok", label, why)

    if url is not None:
        entrances = [("--url", Peer("", Path(), *locate(url, "--url")))]
    else:
        entrances = [(f"{peer.name} の url", peer) for peer in chosen if peer.host]
        if settings.listen and any(not peer.host for peer in chosen):
            entrances.append(("手元の link.listen", Peer("", Path(), *settings.listen, tls=False)))
    show("ok", "設定の [link]")  # 誤りがあれば、ここまで来ない。
    ready = True
    for peer in chosen:
        why = _usable(lambda: read_key(peer.key))
        ready &= not why
        judge(f"{peer.name} との鍵", why)
        judge(f"{peer.name} との鍵のフォルダ", _usable(lambda: check_folder(peer.key.parent)))
    deadline = time.monotonic() + (_WAIT if wait and ready else 0)
    for peer in chosen:
        while True:
            try:
                mark, why, settled = _connection(peer, _listing(config), link)
            except NotRunning as error:
                mark, why = "NG", str(error)
                break
            if settled or time.monotonic() >= deadline:
                break
            time.sleep(2)
        show("NG" if wait and mark == "--" else mark, f"{peer.name} との接続", why)
    for label, entrance in entrances:
        examine(entrance, lambda item, why: judge(f"入口（{label}）: {item}", why))
    return 1 if bad else 0


def run(arguments: list[str], prog: str) -> int:
    """終了コードを返す。できなければ OSError。prog は、link の前に付くコマンドの名前。"""
    link = f"{prog} link"
    parser = argparse.ArgumentParser(prog=link, description="ホスト間の接続と共有鍵を管理します。",
                                     epilog=_USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("operation", choices=("status", "check", "on", "off", "init", "join", "renew"), help="実行する操作")
    parser.add_argument("peer", nargs="?", metavar="相手", help="[link.peers] に登録したホスト名")
    parser.add_argument("--all", action="store_true", help="on・off をすべての相手に適用する")
    parser.add_argument("--url", help="check で調べる入口の URL。省くと設定の url か手元の待受先を使う")
    parser.add_argument("--wait", action="store_true", help=f"check で接続を最長 {_WAIT // 60} 分待つ。つながらなければ NG")
    args = parser.parse_args(arguments)
    if args.all and (args.operation not in ("on", "off") or args.peer):
        parser.error("--all は on と off で、相手の代わりに使えます")
    if (args.url is not None or args.wait) and args.operation != "check":
        parser.error("--url と --wait は check でのみ使えます")
    config = load()
    if (settings := config.link) is None:
        raise OSError(config.link_failure or "設定に [link] がありません。docs/peers.md の「設定」のとおりに加えてください")
    if args.operation == "status":
        return _status(config, _choose(settings, args.peer))
    if args.operation == "check":
        return _check(config, settings, _choose(settings, args.peer), args.url, args.wait, link)
    if args.operation in ("on", "off"):
        chosen = _choose(settings, args.peer)
        if len(chosen) > 1 and not args.all:
            raise OSError(f"相手か --all を指定してください: {_names(chosen)}")
        return _switch(config, chosen, args.operation, link)
    peers = _sharing(settings, args.peer)
    _personal(config)
    if args.operation == "init":
        return _init(settings, peers, link)
    return _join(peers, link) if args.operation == "join" else _renew(settings, peers, link)

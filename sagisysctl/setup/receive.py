"""ユーザーの SSH で共有鍵を受け取り、登録できたときだけ受け渡し用コピーを消す。"""
import os
import re
import subprocess
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE))
from runtime import tools
from runtime.client import ADDRESS
from runtime.config import load
from sagisysctl.shared.common import privileged

HANDOFF = "sagisawa-link-handoff"
HUMAN = 5 * 60  # ユーザーが SSH のパスワードなどを打つ間も含む


def _ssh(server: str, command: str) -> bytes:
    """尋ねる文と失敗の理由は画面に出し、標準出力だけを受け取る。"""
    try:
        done = subprocess.run(["ssh", "-n", "-o", "ConnectTimeout=20", "--", server, command],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=HUMAN)
    except subprocess.TimeoutExpired:
        raise OSError("SSH が 5 分で終わらなかったので止めました") from None
    if done.returncode:
        raise OSError(f"サーバーの操作ができません（終了コード {done.returncode}）。ssh {server} でつながるかを確かめてください。SSH の接続先名は receive.py の第 2 引数に指定してください")
    return done.stdout


def _link(*args: str, key: bytes | None = None) -> int:
    return subprocess.run([str(tools.PYTHON), str(CODE / "sagisysctl/main.py"), "link", *args], input=key).returncode


def receive(peer: str, server: str) -> int:
    link = load().link
    if not link or peer not in link.peers:
        raise OSError("config/system.toml の [link.peers] に相手が登録されているか確認してください")
    path = f"{HANDOFF}/{link.name}.key"
    if privileged():
        raise OSError("root や管理者ではなく、ランタイムを動かす OS ユーザーで実行してください")
    if ADDRESS in os.environ or not sys.stdin.isatty():
        raise OSError("ユーザーの端末で実行してください。会話やパイプからは受け取れません")
    print("[1/3] サーバーから鍵を受け取ります。鍵の値は表示しません。SSH のパスワードを求められたら入力してください")
    output = _ssh(server, f"if test -e {path}; then sed 's/^/KEY /' {path}; else echo NONE; fi")
    if found := re.search(rb"^KEY ([0-9a-f]{64})\r?$", output, re.MULTILINE):
        if _link("join", peer, key=found[1]):
            raise OSError("鍵を置けませんでした。サーバー側の鍵は残してあります")
        print("[2/3] サーバーの受け渡し用の鍵を削除します")
        if b"CLEARED" not in _ssh(server, f"rm -f {path}; rmdir {HANDOFF} 2>/dev/null; test ! -e {path} && echo CLEARED").split():
            raise OSError("サーバー側の受け渡し用の鍵を消せません。同じコマンドをもう一度実行してください")
    elif b"NONE" in output.split():
        print("[2/3] サーバーに受け渡し用の鍵がないため、手元の鍵を確認します")
    else:
        raise OSError("サーバーの鍵の形式が正しくありません")
    print("[3/3] 接続を最長 3 分待ちます")
    if code := _link("check", peer, "--wait"):
        print("まだつながっていません。鍵が NG ならサーバーで受け渡しを準備し直してください")
        return code
    print("つながりました")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[2].startswith("-"):
        sys.exit("使い方: receive.py 相手名 SSH接続名")
    try:
        sys.exit(receive(*sys.argv[1:]))
    except OSError as error:
        sys.exit(str(error))

"""ランタイムの入口。python -m runtime.main か、このファイルの場所を指定して実行する。どちらも、このコードの環境だけを扱う。"""
import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

if not __package__:  # ファイルとして実行すると、このフォルダが検索の先頭になる。
    sys.path[0] = str(Path(__file__).resolve().parents[1])

from runtime import operate, request, start
from runtime.config import HERE, load

_OPERATIONS = {
    "stop": "ランタイムを停止する。実行中のコマンドがあれば停止を断る",
    "restart": "再起動を予約する。統括のバックグラウンド処理とほかの会話のコマンドを中断する",
    "reload": "会話を止めずに AI 接続、シェル MCP、登録、上限、公開と除外を読み直す",
}


def _guarded(work: Callable[[], int]) -> int:
    try:
        return work()
    except KeyboardInterrupt:
        return 130
    except OSError as error:
        print(f"鷺沢システム: {error}", file=sys.stderr)
        return 1


def _operate(command: str) -> int:
    done = operate(HERE.control, command)
    print(done.text)
    return 0 if done.ok else 1


def _parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description="鷺沢システムのランタイムを操作します。操作を省くと、この端末で起動します。",
                                     epilog="終了コード: 0 正常終了（Linux・macOS で直接起動中の Ctrl+C による正常停止を含む）、1 失敗・拒否・未起動、2 引数の誤り、130 操作コマンドの中断")
    parser.add_argument("--inherit", default="", help=argparse.SUPPRESS)  # 再起動の前後で引き継ぐもの
    commands = parser.add_subparsers(dest="command", metavar="操作", title="操作")
    status = commands.add_parser("status", help="会話、タスク、実行中のコマンドを表示する", description="会話、タスク、実行中のコマンドを表示する")
    status.add_argument("--details", action="store_true", help="依頼の本文と、実行中のコマンドの内容も表示する")
    for name, text in _OPERATIONS.items():
        commands.add_parser(name, help=text, description=text)
    commands.add_parser("cui", help="端末で表の統括と話す", description="端末で表の統括と話す")
    commands.add_parser("link", add_help=False, help="ホスト間の接続と共有鍵を管理する（link --help）")
    return parser


def main(arguments: Sequence[str], *, prog: str = "python -m runtime.main") -> int:
    """終了コードを返す。--help と使い方の誤りは SystemExit。prog は、案内に出すコマンドの名前。"""
    if arguments[:1] == ["link"]:  # 引数は、操作ごとに別に読む。
        from runtime.peers.manage import run

        return _guarded(lambda: run(list(arguments[1:]), prog))
    args = _parser(prog).parse_args(arguments)

    def work() -> int:
        match args.command:
            case None:
                return start(load(), inherited=args.inherit)
            case "status":
                print(request(HERE.control, "status --details" if args.details else "status"))
                return 0
            case "cui":
                from runtime.cui import run as chat  # CUI 用のパッケージは、ほかの操作では読み込まない。

                return chat(HERE.api)
            case _:
                return _operate(args.command)

    return _guarded(work)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

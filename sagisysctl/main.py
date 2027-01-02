"""sagisysctl。このコードが属する環境の、設置・常駐・認証を管理する。同じフォルダの sagisysctl と sagisysctl.cmd から呼ばれる。"""
import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from shutil import which

sys.path[0] = str(Path(__file__).resolve().parents[1])  # PYTHONPATH に別の環境があっても、このコードを使う。
from runtime import operate, request, tools
from runtime.config import load
from runtime.main import main as runtime
from runtime.projects import Source, reason
from sagisysctl.shared import chrome, common, computer_use, env, github
from sagisysctl.shared.common import HERE, LOGS, Fail, instance, log, wait

if sys.platform == "win32":
    from sagisysctl import windows as resident
elif sys.platform == "darwin":
    from sagisysctl import macos as resident
else:
    from sagisysctl import linux as resident
if sys.platform != "linux":
    from sagisysctl.shared import web

TOOLS = "git", *(["curl"] if sys.platform != "win32" else [])  # ユーザーが用意するもの
AIS = "claude", "codex"  # ユーザーが用意する、どちらか一方があればよいもの
FREE = "", "help", "install", "status", "stop", "uninstall"  # env がないか壊れていても使える操作
AGAIN = "start で再開できます。次のログイン時にも起動します" if sys.platform != "win32" else "次にログオンしても起動しません。再開には start を実行してください"


def personal() -> None:
    if common.inside():
        raise Fail("この環境の会話からは操作できません。ユーザーの端末で実行してください")


def _configure() -> None:
    """設定の置き場所。なければ空で作り、あるものには触れない。"""
    for place, usable in (HERE.config, HERE.config.is_dir), (HERE.settings, HERE.settings.is_file):
        if os.path.lexists(place) and not usable():
            raise Fail(f"{place} を使えません。何も変えていません。場所とリンク先を確認し、sagisysctl install を再実行してください")
    HERE.config.mkdir(exist_ok=True)
    if not HERE.settings.exists():
        HERE.settings.touch()
        print(f"空の設定ファイルを作りました: {HERE.settings}")


def install() -> int:
    personal()
    env.examine()
    _configure()
    LOGS.mkdir(parents=True, exist_ok=True)
    HERE.secrets.mkdir(mode=0o700, exist_ok=True)
    tools.ENV.mkdir(exist_ok=True)
    resident.check()
    try:
        Source(HERE).load()
        if failure := load().link_failure:
            raise OSError(failure)
    except OSError as error:
        raise Fail(f"設定かプロジェクトの登録に誤りがあります。実行環境・認証・常駐の登録は変更していません。誤りを直してから sagisysctl install を再実行してください\n{reason(error)}") from None
    using = [stop for stop, on in (("stop", bool(instance())), ("web stop", sys.platform != "linux" and web.running())) if on]
    supplied, held = env.supply(running=bool(using))
    if supplied:
        print(f"実行環境を更新しました: {'・'.join(supplied)}")
    sealed = github.seal() if common.registered() else ["secrets/gh"] if github.prepare() else []
    common.environment()  # 認証の設定がそろっていなければ、ここで止める。
    if sealed:
        print(f"AI 用の GitHub の設定を更新しました: {'・'.join(sealed)}")
    first, halted = not resident.exists(), resident.halted()
    try:
        needed = resident.register()
    except (Fail, OSError) as error:
        raise Fail(f"常駐を登録できませんでした。原因を直してから、もう一度 sagisysctl install を実行してください\n{error}") from None
    print("常駐を登録しました" if first else "登録を更新しました" if needed else
          "登録は最新です" if supplied or sealed or held else "登録は最新です。何も変えていません", flush=True)
    if instance():
        if needed:
            print(f"稼働中のランタイムには {needed} で反映してください")
    elif first or not halted:
        try:
            start()
        except (Fail, OSError) as error:
            raise Fail(f"常駐の登録は済みましたが、起動できませんでした。原因を直してから sagisysctl start を実行してください\n{error}") from None
    else:
        print("停止中です。起動するには sagisysctl start を実行してください")
    if held:
        raise Fail("道具・認証・常駐の設定は済みました。Python の仮想環境は稼働中のため入れ替えていません。"
                   f"{'、'.join(f'sagisysctl {each}' for each in (*using, 'install', *(each.replace('stop', 'start') for each in using)))} の順に実行してください")
    return 0


def uninstall() -> int:
    personal()
    residing, serving = resident.exists(), sys.platform != "linux" and web.registered()
    if not residing and not serving:
        print("登録はありません")
        return 0
    if residing:
        stop()
        resident.unregister()
    if sys.platform != "linux" and serving:
        web.stop()
    print("登録を解除しました。code・config・env・data・secrets はそのまま残っています")
    return 0


def start() -> int:
    personal()
    if not resident.exists():
        raise Fail("登録がありません。install で登録してください")

    def up() -> bool:
        if instance():
            return True
        resident.launch()  # 止めた直後は、OS が前の回をまだ実行中とみなして始めないことがあるので、繰り返す。
        return wait(lambda: bool(instance()), 20)

    if not wait(up, 100):
        raise Fail(f"起動を確認できません。常駐ログの末尾:\n{log(8)}")
    print("動いています")
    return 0


def stop(force: bool = False) -> int:
    personal()
    if instance() and not force:
        done = operate(HERE.control, "stop")
        if not done.ok:
            raise Fail(f"{done.text}\n実行中のコマンドがあれば終了後にやり直してください。中断してよい場合は stop --force を使えます")
        if not wait(lambda: not instance(), 60):
            raise Fail("停止を確認できません。sagisysctl log で確認してください")
    if resident.exists():
        resident.halt()
    if instance():
        raise Fail("常駐の外で動いているランタイムがあります。起動した端末で止めてください")
    print(f"止まっています。{AGAIN}")
    return 0


def restart() -> int:
    """予約する。会話から呼ばれたときは待たない（待つと、このコマンドの終わりを待つ再起動が進まない）。"""
    before = instance()
    done = operate(HERE.control, "restart")
    if not done.ok:
        raise Fail(done.text)
    print(done.text, flush=True)
    if not common.inside():
        if not wait(lambda: instance() not in ("", before), 180, 2):
            raise Fail("3 分以内に再起動を確認できませんでした。sagisysctl status で状態を確認してください")
        print("再起動しました")
    return 0


def _runtime() -> tuple[bool, list[str]]:
    try:
        now = json.loads(request(HERE.control, "summary"))
    except (OSError, ValueError):
        halted = resident.halted()
        return halted, ["ランタイム: 停止中（起動するには start）" if halted else "ランタイム: 起動していません（log で原因を確認）"]
    found = [f"ランタイム: {'再起動待ち' if now['restarting'] else '動いている'}"
             f"（会話 {now['talks']}・進行中のタスク {now['tasks']}・実行中のコマンド {now['jobs']}）"]
    if now["failure"]:
        found.append("  注意: 設定を反映できません。最後に読めた内容を使っています")
    if now["obstacle"]:
        found.append("  注意: 統括の AI を使えません")
    return not (now["failure"] or now["obstacle"]), found + [f"別のホスト: {line}" for line in now["peers"]]


def _versions() -> tuple[bool, list[str]]:
    versions = [f"{name} {common.git(place, 'rev-parse', '--short', 'HEAD', check=False) or '不明'}" for name, place in common.places().items()]
    return True, ["版: " + "・".join(versions)]


def _supplies() -> tuple[bool, list[str]]:
    lacking = env.lacking()
    return not lacking, [f"実行環境: {f'sagisysctl install が必要です（{'・'.join(lacking)}）' if lacking else 'そろっています'}"]


def _registration() -> tuple[bool, list[str]]:
    problem = resident.registered()
    found = [f"常駐: {common.NAME}（{problem or resident.WHEN}）"]
    if path := (common.state().get("environment") or {}).get("PATH"):
        missing = [name for name in TOOLS if not which(name, path=path)]
        if not any(which(name, path=path) for name in AIS):
            missing.append("か".join(AIS))
        if missing:
            found.append(f"  登録した PATH で見つからない道具: {'・'.join(missing)}（導入後、使える端末で install を実行）")
    return not problem, found


def _github() -> tuple[bool, list[str]]:
    if not common.registered():
        return True, ["GitHub: AI 用の認証は未登録（登録は github token）"]
    common.environment()
    term, left = github.term()
    soon = "。github token で更新してください" if left is not None and left <= 30 else ""
    return left is None or left > 0, [f"GitHub トークン: {term}{soon}"]


def overview() -> int:
    """場所・OS ユーザー名・秘密を出さないので、そのまま貼って渡せる。"""
    fine = True
    for label, part in ("ランタイム", _runtime), ("版", _versions), ("実行環境", _supplies), ("常駐", _registration), ("GitHub", _github):
        try:
            good, found = part()
        except (Fail, OSError) as error:
            good, found = False, [f"{label}: 確認できません（{error}）"]
        fine &= good
        print(common.scrub("\n".join(found)), flush=True)
    return 0 if fine else 1


def status(details: bool) -> int:
    code = overview()
    if not instance():
        return code
    print()
    return runtime(["status", *(["--details"] if details else [])], prog="sagisysctl") or code


def show(lines: int) -> int:
    print(common.scrub(log(lines)))
    return 0


def _auth() -> int:
    github.auth()
    return 0


def _chrome(run: Callable[[], int]) -> int:
    """ユーザーの Chrome の登録を変えるもの。"""
    personal()
    return run()


def _web(operation: str) -> int:
    if sys.platform == "linux":
        raise Fail("Linux では sagisysctl web は使えません。画面の Web サーバーは systemd で管理してください")
    else:
        if operation in ("start", "stop"):
            personal()
        return {"status": web.status, "start": web.start, "stop": web.stop, "restart": web.restart}[operation]()


def _token() -> int:
    personal()
    HERE.secrets.mkdir(mode=0o700, exist_ok=True)
    HERE.data.mkdir(exist_ok=True)
    resident.check()
    github.token()
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sagisysctl", description="この環境の鷺沢システムを管理します。操作を省くと状態の概要を表示します。",
                                     epilog="終了コード: 0 成功、1 失敗または要確認、2 引数の誤り、130 Ctrl+C")
    parser.set_defaults(run=lambda args: overview(), operation="")
    commands = parser.add_subparsers(metavar="操作", title="操作")

    def add(group: "argparse._SubParsersAction[argparse.ArgumentParser]", name: str, text: str,
            run: Callable[[argparse.Namespace], int]) -> argparse.ArgumentParser:
        found = group.add_parser(name, help=text, description=text)
        found.set_defaults(run=run, operation=name)
        return found

    def usage(args: argparse.Namespace) -> int:
        parser.print_help()
        return 0

    add(commands, "help", "このヘルプを表示する", usage)
    add(commands, "install", "専用の道具と Python の仮想環境を用意・修復し、常駐を登録する。初回は起動し、手動で停止中ならそのままにする", lambda args: install())
    add(commands, "uninstall", "常駐を停止して登録を解除する。環境のファイルは残す", lambda args: uninstall())
    add(commands, "status", "概要と会話、タスク、実行中のコマンドを表示する", lambda args: status(args.details)).add_argument(
        "--details", action="store_true", help="依頼本文と実行中のコマンドの内容も表示する")
    add(commands, "start", "常駐を起動する", lambda args: start())
    add(commands, "stop", f"常駐を停止します。{AGAIN}", lambda args: stop(args.force)).add_argument(
        "--force", action="store_true", help="実行中のコマンドも止める")
    add(commands, "restart", "再起動を予約する。会話の外からは最長 3 分待つ", lambda args: restart())
    add(commands, "reload", "AI 接続、シェル MCP、登録、上限、公開と除外を読み直す", lambda args: runtime(["reload"], prog="sagisysctl"))
    add(commands, "log", "常駐ログの末尾を表示する", lambda args: show(args.lines)).add_argument(
        "lines", nargs="?", type=int, default=40, metavar="行数", help="表示する行数（既定は 40 行）")
    add(commands, "cui", "端末で表の統括と話す", lambda args: runtime(["cui"], prog="sagisysctl"))
    link = commands.add_parser("link", help="ホスト間の接続と共有鍵を管理する（link --help）")
    link.set_defaults(operation="link")  # 引数は、main でランタイムに渡す。
    browser = add(commands, "chrome", chrome.TEXTS["help"], usage).add_subparsers(metavar="操作", title="操作", required=True)
    for name, run in (("install", lambda args: _chrome(chrome.install)), ("build", lambda args: chrome.build()),
                      ("status", lambda args: chrome.status()), ("uninstall", lambda args: _chrome(chrome.uninstall))):
        add(browser, name, chrome.TEXTS[f"help_{name}"], run).set_defaults(operation="chrome")  # env が要る。
    screen = add(commands, "web", "localhost の画面を管理する（macOS・Windows）。操作を省くと状態と URL を表示する",
                 lambda args: _web("status")).add_subparsers(metavar="操作", title="操作")
    for name, text, run in (
        ("start", "今のソースから画面をビルドして起動する。次回からはログイン時に自動で起動する（ユーザーの端末のみ）", lambda args: _web("start")),
        ("stop", "画面の配信を止め、自動起動の登録を解除する（ユーザーの端末のみ）", lambda args: _web("stop")),
        ("restart", "自動起動の登録があれば、画面をビルドし直して再起動する", lambda args: _web("restart")),
    ):
        add(screen, name, text, run).set_defaults(operation="web")  # env が要る。
    operator = add(commands, "computer_use", computer_use.TEXTS["help"], usage).add_subparsers(metavar="操作", title="操作", required=True)
    add(operator, "build", computer_use.TEXTS["help_build"], lambda args: computer_use.build())
    accounts = add(commands, "github", "AI 用の GitHub 認証を管理する（github --help）", usage).add_subparsers(metavar="操作", title="操作", required=True)
    add(accounts, "auth", "Git と gh が AI 用のトークンを使うか確認する", lambda args: _auth())
    add(accounts, "token", "AI 用のトークンを登録・更新する（ユーザーの端末のみ）", lambda args: _token())
    return parser


def main(arguments: list[str]) -> int:
    try:
        if common.privileged():
            raise Fail("root や管理者ではなく、ランタイムを動かす OS ユーザーで実行してください")
        os.environ["PATH"] = tools.ahead(os.environ["PATH"])
        link = arguments[:1] == ["link"]
        args = _parser().parse_args(arguments[:1] if link else arguments)
        if args.operation not in FREE and not tools.active():
            raise Fail(f"専用の実行環境（env）を使えません。{tools.GUIDE}")
        if link:
            return runtime(arguments, prog="sagisysctl")
        code: int = args.run(args)
        return code
    except KeyboardInterrupt:
        return 130
    except (Fail, OSError, subprocess.SubprocessError) as error:
        print(f"sagisysctl: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

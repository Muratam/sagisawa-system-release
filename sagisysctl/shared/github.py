"""AI 用の GitHub の token。ユーザーが貼った値を確かめてから、AI 用の gh の設定（secrets/gh/）に置く。

値は画面・引数・記録に出さない。`gh auth login` は使わない。別の GH_CONFIG_DIR でも OS の資格情報の保管場所（Windows の
資格情報マネージャー、macOS のキーチェーン）の項目を消したり、そこにユーザーのログインがあるとそちらを使う形で書いたりするため、gh の設定の形で直に書く。
"""
import json
import os
import re
import sys
from collections.abc import Mapping
from datetime import date
from getpass import getpass
from pathlib import Path
from shlex import quote
from socket import gethostname
from urllib.error import HTTPError, URLError

from runtime import tools
from runtime.config import load
from runtime.github import USER, fetch
from runtime.projects import Source, reason

from .common import (
    CODE, GH, HERE, SERVICE, UNSET, Fail, environment, git, inside, program, registered, remember, run, state, stored, write,
)

ENDLESS = "none"  # 期限なし
LONGEST = 400  # 日。GitHub の期限は 366 日までなので、これより先の日付は期限なしとみなす
TEMPLATE = Path(__file__).resolve().with_name("template")
_EXTRA = "\tautocrlf = input\n\tlongpaths = true\n" if sys.platform == "win32" else ""  # gitconfig の末尾の [core] に足す
_HOW = """
  AI 用の GitHub トークン（fine-grained）を入力してください。入力した値は表示されません。
  作成ページ https://github.com/settings/personal-access-tokens/new
  対象リポジトリと権限は GitHub で確認してください。ここでは検査しません。
"""


def author() -> str:
    """コミットの作成者名。[link] の name か、なければ OS のホスト名から作る。"""
    config = load()
    if config.link_failure:
        raise Fail(config.link_failure)
    name = config.link.name if config.link else re.sub(r"[^\w-]", "-", gethostname().partition(".")[0]).lower()
    return "sagisawa (claude)" if name == "sagisawa" else f"sagisawa-{name} (claude)"


def examine(token: str) -> tuple[str, int, str]:
    """token の持ち主の名前と番号、期限。使えなければ Fail。"""
    try:
        with fetch(USER, token) as response:
            user, given = json.load(response), response.headers.get("GitHub-Authentication-Token-Expiration", "")[:10]
            return str(user["login"]), int(user["id"]), given or ENDLESS
    except HTTPError as error:
        raise Fail(f"GitHub がこのトークンを受け付けません（{error.code}）。コピーし直してください") from None
    except (URLError, TimeoutError) as error:
        raise Fail(f"GitHub につながりません（{type(error).__name__}）。ネットワークを確かめて、やり直してください") from None
    except (ValueError, LookupError, TypeError):
        raise Fail("GitHub の応答を読めません。やり直してください") from None


def store(login: str, number: int, token: str) -> None:
    config, hosts = ((TEMPLATE / name).read_text(encoding="utf-8") for name in ("config.yml", "hosts.yml"))
    identify(login, f"{number}+{login}@users.noreply.github.com" if number else f"{login}@localhost")
    write(GH / "config.yml", config.encode())
    write(GH / "hosts.yml", hosts.format(login=login, token=token).encode())


def identify(login: str, email: str) -> None:
    """ユーザーの ~/.gitconfig の代わりに使わせるもの。"""
    gitconfig = (TEMPLATE / "gitconfig").read_text(encoding="utf-8") + _EXTRA
    write(GH / "gitconfig", gitconfig.format(email=email, author=author()).encode())
    _align(GH, "--file", str(GH / "gitconfig"))


def prepare() -> bool:
    """登録前の設定をそろえる。変えたか。

    gh は、設定に token がないと、GH_CONFIG_DIR が別でも OS の資格情報の保管場所にあるユーザーの token を使う。使えない値を置いて防ぐ。
    """
    def read() -> list[bytes]:
        return [path.read_bytes() for path in sorted(GH.glob("*"))]

    if registered():
        return False
    before = read()
    store(UNSET, 0, UNSET)
    return read() != before


def ask() -> tuple[str, str, int, str]:
    """ユーザーに貼ってもらい、確かめる。token、持ち主の名前と番号、期限。"""
    print(_HOW, flush=True)
    for _ in range(3):
        token = getpass("  トークンを貼り付けて Enter: ").strip()
        try:
            if not re.fullmatch(r"github_pat_\w{20,}", token):
                raise Fail("github_pat_ で始まる fine-grained トークンを入力してください")
            return token, *examine(token)
        except Fail as error:
            print(f"  {error}")
    raise Fail("トークンを確認できなかったため、登録は変更していません")


def term() -> tuple[str, int | None]:
    """期限の表示と、残りの日数。期限なしと、控えがないときの日数は None。"""
    saved = state().get("expires")
    try:
        left = (date.fromisoformat(str(saved)) - date.today()).days
    except ValueError:
        return "期限なし" if saved == ENDLESS else "期限の控えなし", None
    if left > LONGEST:
        return "期限なし", None
    return (f"期限まで {left} 日" if left > 0 else "期限切れ"), left


def _copies() -> dict[str, Path]:
    """AI 用の token だけを使わせる作業コピー。本体・設定・登録したプロジェクトのうち、Git で管理されているもの。"""
    found = dict[str, Path]()
    projects = [(project["name"], Path(project["path"])) for project in Source(HERE).load().projects]
    for name, folder in ("本体", CODE), ("設定", HERE.config.resolve()), *projects:
        root = git(folder, "rev-parse", "--show-toplevel", check=False)
        if root and Path(root) not in found.values():
            found[name] = Path(root)
    return found


def _helper(gh: str, folder: Path) -> str:
    """git が sh で動かす行。Windows でも sh なので、区切りは / にして引用する。"""
    return f"!GH_CONFIG_DIR={quote(folder.as_posix())} {quote(Path(gh).as_posix())} auth git-credential"


def _align(place: Path, *file: str) -> bool:
    """place の git の設定 file が、AI 用の token だけを使うようにする。変えたか。

    環境変数や PATH が違う端末からも使えるように、場所をすべて書く。gh の場所には版が入るので、更新したら install が書き直す。
    空の 1 つ目が、Git の配布元が決めたもの（manager・osxkeychain）とユーザーの設定を消す。
    """
    helpers = ["", _helper(str(tools.program("gh")), GH)]
    if git(place, "config", *file, "--null", "--get-all", "credential.helper", check=False).split("\0")[:-1] == helpers:
        return False
    git(place, "config", *file, "--unset-all", "credential.helper", check=False)
    for helper in helpers:
        git(place, "config", *file, "--add", "credential.helper", helper)
    return True


def seal() -> list[str]:
    """認証の置き場所と、作業コピー（その worktree も含む）の設定をそろえる。変えたものの名前。"""
    found = ["secrets/gh"] if _align(GH, "--file", str(GH / "gitconfig")) else []
    return found + [name for name, place in _copies().items() if _align(place, "--local")]


def _answered(place: Path, env: Mapping[str, str]) -> bool:
    """git に資格情報を尋ね、答えたのが AI 用の token かを見る。値は表示しない。"""
    code, output = run([program("git"), "-C", str(place), "credential", "fill"], stdin=b"protocol=https\nhost=github.com\n\n",
                       env=env, timeout=60)
    found = re.search(r"^password=(.*)$", output, re.MULTILINE)
    return code == 0 and found is not None and bool(stored()) and found[1].strip() == stored()


def _tools() -> None:
    """途中で見つからずに、書きかけの設定や、別の理由に見える失敗を残さないように、先に確かめる。"""
    program("git")
    tools.program("gh")


def auth() -> None:
    """git と gh が、AI 用の token だけを使うか。会話のコマンドからは、受け継いだ環境変数のままで見る。"""
    if not registered():
        raise Fail("AI 用の GitHub 認証がありません。sagisysctl github token で登録してください")
    _tools()
    wanted = environment()
    env = dict(os.environ) if inside() else wanted
    if missing := [name for name in ("GIT_CONFIG_GLOBAL", "GH_CONFIG_DIR") if env.get(name) != wanted[name]]:
        raise Fail(f"環境変数 {'・'.join(missing)} が届いていません。ユーザーの資格情報を使うおそれがあるので、GitHub の操作を止めて報告してください")
    for label, place in [("作業コピーの外", HERE.data), *_copies().items()]:
        if not _answered(place, env):
            raise Fail(f"{label}の Git が AI 用のトークンを使っていません。git config --show-origin --get-all credential.helper を見てください")
    code, output = run([str(tools.program("gh")), "auth", "token"], env=env, timeout=60)
    if code or output.strip() != stored():
        raise Fail("gh が AI 用のトークンを使っていません")
    print("Git（作業コピーの内外）と gh が AI 用のトークンを使うことを確認しました")


def token() -> None:
    """登録と更新。確かめられなければ、何も変えない。"""
    if inside() or not sys.stdin.isatty():
        raise Fail("ユーザーの端末で実行してください")
    _tools()
    try:  # 貼る前に、設定と登録の誤りを知らせる。
        author()
        Source(HERE).load()
    except OSError as error:
        raise Fail(f"設定かプロジェクトの登録に誤りがあります。トークンは変更していません。誤りを直してから sagisysctl github token を再実行してください\n{reason(error)}") from None
    value, login, number, expiry = ask()
    fresh = not registered()
    SERVICE.mkdir(parents=True, exist_ok=True)
    store(login, number, value)
    remember(expires=expiry)
    seal()
    print("トークンを登録しました" + ("。稼働中のランタイムには sagisysctl restart で反映してください" if fresh else ""))
    auth()

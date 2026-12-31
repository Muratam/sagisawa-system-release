"""Windows で、作業場所の準備と片付けをするコマンド。Linux では同じことを runtime/platform/linux/ の bash で行う。

使い方: worktree_commands.py create|remove|discard <作業場所> <枝> か、worktree_commands.py sweep <フォルダ>。cwd はプロジェクト。
"""
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path


def _git(*args: str) -> str:
    done = subprocess.run(["git", "-c", "core.longpaths=true", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    if done.returncode:
        sys.exit(done.returncode)
    return done.stdout.decode("utf-8", "replace").strip()


def _fetch() -> str:
    """既定枝の最新を取り込み、その名前を返す。origin/HEAD が未設定のコピーもあるため、リモートに尋ねる。"""
    for line in _git("ls-remote", "--symref", "origin", "HEAD").splitlines():
        found, _, name = line.partition("\t")
        if name == "HEAD" and found.startswith("ref: refs/heads/"):
            base = found.removeprefix("ref: refs/heads/")
            _git("fetch", "--quiet", "origin", f"+refs/heads/{base}:refs/remotes/origin/{base}")
            return f"origin/{base}"
    sys.exit("origin の既定枝が分かりません")


def _create(tree: str, branch: str) -> None:
    base = _fetch()
    if subprocess.run(["git", "check-ignore", "-q", tree]).returncode:
        sys.exit(".claude/worktrees/ を Git の管理から除外してください")
    _git("worktree", "add", "--no-track", "-b", branch, tree, base)


def _registered(tree: str) -> bool:
    path = Path(tree).resolve()
    return any(Path(line.removeprefix("worktree ")).resolve() == path
               for line in _git("worktree", "list", "--porcelain").splitlines() if line.startswith("worktree "))


def _remove(tree: str, branch: str, ignored: bool) -> None:
    """git はジャンクションを残して成功したり、途中まで消して失敗したりする。登録が消えていれば、残りを自分で消す。

    枝は残りより先に消す。登録も枝もない場所は、確かめ終えた片付けの残りと分かり、やり直しで続きを消せる。
    """
    if not _registered(tree) and subprocess.run(["git", "show-ref", "--quiet", f"refs/heads/{branch}"]).returncode == 1:
        return _sweep(tree)
    base = _fetch()
    if _git("-C", tree, "symbolic-ref", "--short", "HEAD") != branch:
        sys.exit("別の枝を使用中です")
    if left := _git("-C", tree, "status", "--porcelain", "--untracked-files=all", *(["--ignored"] if ignored else [])):
        sys.exit(f"残っているファイルがあります\n{left}")
    if subprocess.run(["git", "merge-base", "--is-ancestor", branch, base]).returncode:
        sys.exit("未マージのコミットがあります")
    done = subprocess.run(["git", "-c", "core.longpaths=true", "worktree", "remove", tree], stdin=subprocess.DEVNULL)
    if _registered(tree):
        sys.exit(done.returncode or 1)
    _git("branch", "--quiet", "-D", branch)
    if os.path.lexists(tree):
        _sweep(tree)


def _sweep(place: str) -> None:
    """リンクとジャンクションはたどらず、それ自体だけを消す。読み取り専用のファイルも消す。"""
    path = Path(place)
    if not path.is_dir() or path.resolve() != path:
        sys.exit(f"消す場所がフォルダではありません: {place}")

    def retry(remove: object, name: str, _: object) -> None:
        if callable(remove):
            os.chmod(name, stat.S_IWRITE)
            remove(name)

    try:
        shutil.rmtree(f"\\\\?\\{path}", onexc=retry)
    except OSError:
        sys.exit(f"消せないものが残っています: {path}")


def main(action: str, *args: str) -> None:
    if action == "create":
        _create(*args)
    elif action in ("remove", "discard"):
        _remove(args[0], args[1], action == "remove")
    elif action == "sweep":
        _sweep(*args)


if __name__ == "__main__":
    main(*sys.argv[1:])

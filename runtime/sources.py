import subprocess

from .config import CODE


def version() -> str:
    """今のリポジトリのコミット。未コミットの変更があれば -dirty が付く。分からなければ空。"""
    try:
        return subprocess.run(
            ["git", "--no-optional-locks", "describe", "--always", "--dirty", "--abbrev=12", "--exclude=*"],
            cwd=CODE, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _read(name: str) -> bytes | None:
    """なければ None。"""
    try:
        return (CODE / name).read_bytes()
    except FileNotFoundError:
        return None


class Fixed:
    """再読込の対象にならないファイル。起動後に変わっていたら、起動時の処理と混ぜずに再起動を求める。"""

    def __init__(self, *names: str) -> None:
        self._sources = {name: _read(name) for name in names}

    def changed(self) -> list[str]:
        return [name for name, source in self._sources.items() if _read(name) != source]

    def check(self) -> None:
        if changed := self.changed():
            raise RuntimeError(f"{'・'.join(changed)} も変わっているため、再起動が必要です")


def resident() -> list[str]:
    """起動時に読み込み、再起動まで使い続けるファイル。再読込できるもの、使うたびに読むもの、別のプロセスだけが使うものは除く。"""
    from .adaptors import PROVIDERS

    apart = {*(f"runtime/adaptors/{name}/__init__.py" for name in PROVIDERS), "mcps/shell/implementation.py",
             "runtime/platform/windows/worktree_commands.py", "runtime/adaptors/agy/relay.py",
             "runtime/peers/manage.py", "runtime/peers/probe.py", "runtime/chrome/native/host.py"}
    found = (path.relative_to(CODE).as_posix() for folder in ("runtime", "mcps") for path in (CODE / folder).rglob("*.py"))
    return sorted(name for name in found if name not in apart and not name.startswith(("runtime/cui/", "runtime/web/")))

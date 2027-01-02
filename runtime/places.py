"""保存先の配置。番号と用途だけで場所が決まるため、場所は記録しない。"""
from contextlib import suppress
from pathlib import Path

from . import platform

# タスクに属さず、会話ごとに作業場所を持つ役割と、それをまとめるフォルダ。空は会話の外（ユーザー）で、番号も空なので 1 か所だけになる。
_OWN = {"chat": "chats", "supervisor": "supervisors", "anonymous": "anonymous", "partner": "partners", "": "user"}
# ランタイムが作業場所の直下に作るフォルダ。同じ名前のファイルを置くと、後で作れなくなる。
RESERVED = ("files", "generated", "chrome", "computer_use", "streaming")


class Places:
    def __init__(self, runtime: Path) -> None:
        """runtime は保存先の runtime/。"""
        self.runtime = runtime.resolve()
        self.root = self.runtime.parent
        self.workspaces = self.root / "workspaces"
        self.tasks = self.workspaces / "tasks"
        self.tmp = self.root / "tmp"  # 終わったタスクの分を、番号ごとに中身ごと消す。

    def kept(self, role: str, number: str) -> Path:
        """残すファイルの場所。同じタスクのワーカーとレビュワーは同じ場所を使う。"""
        return (self.workspaces / _OWN[role] if role in _OWN else self.tasks) / number

    def room(self, role: str, number: str) -> Path:
        """会話の作業場所。"""
        return self.kept(role, number) if role in _OWN else self.tmp / number

    def visitor(self, host: str, role: str, number: str) -> Path:
        """別のホストの会話が、こちらに置くファイルの場所。host は認証済みの接続の名前"""
        return self.workspaces / "peers" / host / self.kept(role, number).relative_to(self.workspaces)

    def uploads(self, role: str, number: str) -> Path:
        """ユーザーの添付。AI が作ったファイルと混ざらないように分ける。"""
        return self.kept(role, number) / "files"

    def uploaded(self, path: Path) -> bool:
        """ユーザーの添付の場所か、その中か。"""
        return path.is_relative_to(self.workspaces) and path.relative_to(self.workspaces).parts[2:3] == ("files",)

    def state(self, provider: str) -> Path:
        """再開に使う記録の場所。AI の CLI の保存先は、全会話で共有する conversations/<AI>/ にまとめる。"""
        return self.root / "conversations" / provider

    def make(self, place: Path) -> None:
        """途中の段も含めて作る。リンクに置き換わっていれば断る。"""
        path = self.root
        for part in place.relative_to(self.root).parts:
            path /= part
            path.mkdir(exist_ok=True)
            if platform.linked(path):
                raise ValueError(f"保存先がリンクに置き換わっています。中身を確かめてください: {path}")

    def prepare(self, role: str, number: str) -> Path:
        """起動・再開のたびに呼ぶ。片付けた後でも、同じ場所を作り直す。"""
        self.make(self.kept(role, number))
        room = self.room(role, number)
        self.make(room)
        return room

    def discard(self, role: str, number: str) -> None:
        """AI に何も渡さなかった会話の場所を消す。ファイルがあれば残し、ほかの会話も使うタスクの場所と記録の場所には触れない。"""
        if role in _OWN and role != "partner":  # 新しい会話に引き継ぐ。
            with suppress(OSError):
                self.room(role, number).rmdir()

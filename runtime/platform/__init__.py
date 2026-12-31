"""OS ごとの違いをまとめた層。使い方は docs/architecture.md の「OS ごとの違い」にある。

ほかのモジュールは、OS を見分けずにここの名前だけを使う。Linux と macOS で同じものは posix.py にある。
"""
import sys

if sys.platform == "win32":
    from .windows import (
        CALL, CERTIFICATES, CHROME, CLAUDE_DENY, CLAUDE_STRICT, CODEX_VARIABLES, COMPUTER_USE, NAME, SHELL_FIELDS, SHELL_INTRO, SHELL_TIPS, TRAITS,
        UNQUOTABLE, UNQUOTABLE_NAMES, claude_login, create_command, decode, metrics, policies, program, remove_command,
        remove_tmp_command,
    )
    from .windows.files import (
        create_private, descend, entries, fold, guard, inspect, kind, link_folder, link_target, linked, local, location,
        mark, nameable, occupied, open_beneath, open_file, owned, private, readable, real, rename_new, secluded, storable,
        sync_folder, unlinkable,
    )
    from .windows.lifecycle import STOPS, Seat, farewell, hold, oversee
    from .windows.processes import KILLED, Peer, exited, identity, inside, kill, owner, read_pipe, spawn, stop_group
    from .windows.shell import forward, runnable, shell
    from .windows.sockets import LocalServer, addresses, clear, connect, control, hang_up, listen, peer, personal, protect, take
else:
    from .posix import (
        CALL, KILLED, SHELL_FIELDS, STOPS, UNQUOTABLE, UNQUOTABLE_NAMES, LocalServer, clear, connect, create_private, decode,
        descend, entries, farewell, forward, hang_up, hold, inspect, kind, link_folder, link_target, linked, listen, mark, nameable,
        open_beneath, open_file, oversee, owned, program, read_pipe, readable, rename_new, runnable, storable, sync_folder, take, unlinkable,
    )
    if sys.platform == "darwin":
        from .macos import (
            CERTIFICATES, CHROME, CLAUDE_DENY, CLAUDE_STRICT, CODEX_VARIABLES, COMPUTER_USE, NAME, SHELL_INTRO, SHELL_TIPS, TRAITS, Peer, Seat, addresses, claude_login, control,
            create_command, exited, fold, guard, identity, inside, kill, local, location, metrics, occupied, owner, peer, personal,
            policies, private, protect, real, remove_command, remove_tmp_command, secluded, shell, spawn, stop_group,
        )
    else:
        from .linux import (
            CERTIFICATES, CHROME, CLAUDE_DENY, CLAUDE_STRICT, CODEX_VARIABLES, COMPUTER_USE, NAME, SHELL_INTRO, SHELL_TIPS, TRAITS, Peer, Seat, addresses, claude_login, control,
            create_command, exited, fold, guard, identity, inside, kill, local, location, metrics, occupied, owner, peer, personal,
            policies, private, protect, real, remove_command, remove_tmp_command, secluded, shell, spawn, stop_group,
        )

SHELL_NOTE = SHELL_INTRO + (
    "runtime_api・jq・rg も使える。"
    "\ncwd は実行先の絶対パスか、会話の作業場所からの相対パス。\n"
    "background が真ならすぐにジョブ番号だけを返す。偽なら終了を待ち、番号・出力・終了コードを返す。"
    "more が真なら続きは output(number, offset=next_offset) で読む。"
) + SHELL_TIPS

__all__ = [
    "CALL", "CERTIFICATES", "CHROME", "CLAUDE_DENY", "CLAUDE_STRICT", "CODEX_VARIABLES", "COMPUTER_USE", "KILLED", "NAME", "SHELL_FIELDS", "SHELL_NOTE", "STOPS", "TRAITS",
    "UNQUOTABLE", "UNQUOTABLE_NAMES", "LocalServer", "Peer", "Seat", "addresses", "claude_login", "clear", "connect", "control", "create_command",
    "create_private", "decode", "descend", "entries", "exited", "farewell", "fold", "forward", "guard", "hang_up", "hold", "identity", "inside",
    "inspect", "kill", "kind", "link_folder", "link_target", "linked", "listen", "local", "location", "mark", "metrics",
    "nameable", "occupied", "open_beneath", "open_file", "oversee", "owned", "owner", "peer", "personal", "policies",
    "private", "program", "protect", "read_pipe", "readable", "real", "remove_command", "remove_tmp_command", "rename_new", "runnable", "secluded", "shell",
    "spawn", "stop_group", "storable", "sync_folder", "take", "unlinkable",
]
# 再読込の対象にならない。AI 接続とシェル MCP は、これが変わっていれば再起動を求める。使うたびに読む windows/worktree_commands.py は含めない。
SOURCES = (
    "runtime/platform/__init__.py", "runtime/platform/posix.py", "runtime/platform/linux/__init__.py", "runtime/platform/macos/__init__.py",
    "runtime/platform/macos/processes.py", "runtime/platform/windows/__init__.py", "runtime/platform/windows/files.py",
    "runtime/platform/windows/lifecycle.py", "runtime/platform/windows/native.py", "runtime/platform/windows/processes.py",
    "runtime/platform/windows/shell.py", "runtime/platform/windows/sockets.py",
)

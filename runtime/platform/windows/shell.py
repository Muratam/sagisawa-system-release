"""会話のコマンドを PowerShell で動かす。"""
import sys

assert sys.platform == "win32"  # 型の検査を、Windows のときだけにする。

import re
import subprocess
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryFile
from typing import IO
from weakref import finalize

from ... import tools
from .processes import spawn

# 会話のコマンドは、この前置きから呼ぶ。命令の失敗で止め、終了コードを決める（finally は、ループの外の break でも動く）。
# exit で終えると、表示を待っている出力が消えるため、SetShouldExit を使う。幅は、長いパスを折り返させないためのもの。
# catch の中で失敗すると、元のエラーと表示を待っている出力が消える。WriteErrorException の型は、Utility モジュールが読まれるまで見つからないため、名前で比べる。
_START = """$global:ErrorActionPreference = 'Stop'
$global:ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
$PSStyle.OutputRendering = 'PlainText'
$Host.UI.RawUI.BufferSize = [Management.Automation.Host.Size]::new(500, 50)
$sagisawaFailed = $false
try { & 'SCRIPT' }
catch {
  $sagisawaFailed = $true
  if ($_.Exception.GetType().Name -eq 'WriteErrorException') { "Write-Error: $_" } else { $_ }
}
finally { $Host.SetShouldExit($sagisawaFailed ? 1 : [int]$LASTEXITCODE) }"""


def _quoted(path: Path) -> str:
    """単一引用符の中に書く形。"""
    return re.sub("(['‘’‚‛])", r"\1\1", str(path))


def runnable(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in (".exe", ".cmd", ".bat", ".ps1")


def forward(folder: Path, name: str, target: Path) -> None:
    """exit を書かない .ps1 が前の終了コードを返さないように、先に 0 にする。"""
    (folder / f"{name}.ps1").write_text(f"""$global:LASTEXITCODE = 0
if ($MyInvocation.ExpectingInput) {{ $input | & '{_quoted(target)}' @args }}
else {{ & '{_quoted(target)}' @args }}
exit $LASTEXITCODE
""", encoding="utf-8")


def shell(command: str, cwd: Path, output: IO[bytes], stdin: str, env: Mapping[str, str]) -> subprocess.Popen[bytes]:
    """行数や長さによらず、スクリプトに書いて PowerShell で動かす。output は <保存先>/runtime/outputs/<番号>。"""
    pwsh = tools.program("powershell")
    log = Path(output.name)
    script = scripts(log.parent.parent) / f"{log.name}.ps1"
    script.parent.mkdir(exist_ok=True)
    script.write_text(command, encoding="utf-8", newline="")
    start = _START.replace("SCRIPT", _quoted(script))
    env = {**env, "SAGISAWA_SYSTEM_PYTHON": sys.executable, "PYTHONIOENCODING": "utf-8", "POWERSHELL_TELEMETRY_OPTOUT": "1", "POWERSHELL_UPDATECHECK": "Off"}
    try:
        with TemporaryFile() as given:  # 子も閉じると消える。
            given.write(stdin.encode())
            given.seek(0)
            # 入力がなければ NUL を渡す。空の通常ファイルだと、パスを省いた rg が標準入力を検索し、何も見つからない。
            process = spawn([str(pwsh), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", start],
                            cwd=cwd, stdin=given if stdin else subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, env=env)
    except BaseException:
        script.unlink(missing_ok=True)
        raise
    finalize(process, discard, script)
    return process


def scripts(runtime: Path) -> Path:
    return runtime / "scripts"


def discard(path: Path) -> None:
    with suppress(OSError):
        path.unlink()

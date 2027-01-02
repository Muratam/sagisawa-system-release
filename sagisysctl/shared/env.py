"""環境の env/ を作り、直し、更新する。使うのは install と computer_use build だけ。

ユーザーの Python の標準ライブラリだけで動く。どれも一時の場所で確かめてから置き、最後に installed.json を差し替えて使い始める。
版を上げるとき: 公式のリリースが示すハッシュを見て、version と files を一緒に替える。
"""
import json
import os
import subprocess
import sys
import tarfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from hashlib import file_digest, sha256
from pathlib import Path, PurePosixPath
from platform import machine, python_version
from shutil import copyfileobj, rmtree
from tempfile import TemporaryDirectory
from typing import IO
from urllib.request import urlopen
from zipfile import ZipFile

from runtime import platform, tools
from runtime.computer_use import program
from runtime.tools import ENV, INSTALLED, VENV

from .common import CODE, HERE, Fail, certificates, move, run, swap, tail, write


@dataclass(frozen=True)
class Tool:
    version: str
    url: str  # 配布物のある場所
    files: Mapping[str, tuple[str, str]]  # OS と CPU → 配布物の名前とハッシュ。書庫でなければ、それが実行ファイル
    whole: bool = False  # 実行ファイルだけでなく、中身をすべて使う
    hash: str = "sha256"  # 配布元が示すハッシュの種類


_GITHUB = "https://github.com"
TOOLS = {
    "uv": Tool("0.14.0", f"{_GITHUB}/astral-sh/uv/releases/download/0.14.0", {
        "linux-x64": ("uv-x86_64-unknown-linux-musl.tar.gz", "faea6f7a44be208b108a0356a889cad02491e558920276c8622cf8c9d2caca08"),
        "linux-arm64": ("uv-aarch64-unknown-linux-musl.tar.gz", "b2e6fd5c9810c7a510850c23d53b673c46c38cbdf88c20c20a4e2f2fcc6c699c"),
        "macos-x64": ("uv-x86_64-apple-darwin.tar.gz", "07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45"),
        "macos-arm64": ("uv-aarch64-apple-darwin.tar.gz", "9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1"),
        "windows-x64": ("uv-x86_64-pc-windows-msvc.zip", "4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f"),
    }),
    "gh": Tool("2.108.0", f"{_GITHUB}/cli/cli/releases/download/v2.108.0", {
        "linux-x64": ("gh_2.108.0_linux_amd64.tar.gz", "09e70fd99387e52be0194131aafbac111d3404970ccc0a936f77654bba5f691e"),
        "linux-arm64": ("gh_2.108.0_linux_arm64.tar.gz", "46bb1b078dc84ce817b6a14dc1eeb3e1d7c7e6c16f61a84b73ed8a2f4466df02"),
        "macos-x64": ("gh_2.108.0_macOS_amd64.zip", "6cbee34b495083414c5d24539741b1cd0628ac96f8ee1007ca205f1a4a3f50c4"),
        "macos-arm64": ("gh_2.108.0_macOS_arm64.zip", "1d64e18a3b08c9c22109179b4c7e71efee59851afdcf36a67f0dbedbb77dc509"),
        "windows-x64": ("gh_2.108.0_windows_amd64.zip", "fbf16c540c4c167fd0b55da15e52cd62ee47a36bdb54e3092583699eff301ef7"),
    }),
    "jq": Tool("1.8.2", f"{_GITHUB}/jqlang/jq/releases/download/jq-1.8.2", {
        "linux-x64": ("jq-linux-amd64", "b1c22172dd303f3be49e935aa56aa48a8b7a46e0bc838b4997d3bb451495870f"),
        "linux-arm64": ("jq-linux-arm64", "8b85c817833814ddca00a144c33705546355afccf0cf39b188f3cdb48b852309"),
        "macos-x64": ("jq-macos-amd64", "e94b266e3c26690550006abe63152b782280f4e14374accdf04cbde844f00bc0"),
        "macos-arm64": ("jq-macos-arm64", "2d75340ba57a4b4b4c8708a21c2dc8e958a48aaa8bba13b27f77f6e4c0eca07e"),
        "windows-x64": ("jq-windows-amd64.exe", "a6fc67fedaf9128a3309a1e2ebb8b986aeccf70122ee46d2cb4849e423f0c627"),
    }),
    "ripgrep": Tool("16.0.0", f"{_GITHUB}/BurntSushi/ripgrep/releases/download/16.0.0", {
        "linux-x64": ("ripgrep-16.0.0-x86_64-unknown-linux-musl.tar.gz", "54268ab4643c00a290a29b0086066d64b3f56236dd805ec64629a86f9bd29fd0"),
        "linux-arm64": ("ripgrep-16.0.0-aarch64-unknown-linux-musl.tar.gz", "374f1886be881e8e8683d7107278f7af1b6017fda75eb97de71f5783f42b0110"),
        "macos-x64": ("ripgrep-16.0.0-x86_64-apple-darwin.tar.gz", "aa9183b0e0bfac03c5818895ad18b75001c402d230063898abfe5a58cd413caa"),
        "macos-arm64": ("ripgrep-16.0.0-aarch64-apple-darwin.tar.gz", "5a145656d5067144001bfce6648767fd3254599aa736f1ffdb7fb907760b8ca1"),
        "windows-x64": ("ripgrep-16.0.0-x86_64-pc-windows-msvc.zip", "f418ae83e63046a94a7b5f3a44bf3a169f66e689164856ecee02547131c73931"),
    }),
    # 画面のビルド（webui.py）に使う。長期サポート版で、2029-04-30 まで。ハッシュは公式の SHASUMS256.txt にある。
    "node": Tool("26.15.1", "https://nodejs.org/dist/v26.15.1", {
        "linux-x64": ("node-v26.15.1-linux-x64.tar.gz", "1866b4e5a0116e006cdffd40c32980429760613406df18fa5e8900efd0a662cd"),
        "linux-arm64": ("node-v26.15.1-linux-arm64.tar.gz", "445cbe20f8dd106dabd470c81bcb0f7758684dac81dc2b68dffcb8af6de927b5"),
        "macos-x64": ("node-v26.15.1-darwin-x64.tar.gz", "e03baed9ebdf74d98987bff133984d3546458ace517fe6669c6e995ff0c61a32"),
        "macos-arm64": ("node-v26.15.1-darwin-arm64.tar.gz", "61736b6519adcc3142aba5a7cffe0763cd750f96b58a27ea4c95f109d9fe6515"),
        "windows-x64": ("node-v26.15.1-win-x64.zip", "d2547f11d5f9b9d227c73ae32ce7c47ea9acfdf1fe77421268909c5e0c37de1e"),
    }, whole=True),
    # 会話のコマンドを動かす。長期サポート版で、2028-11-14 まで。
    "powershell": Tool("7.6.11", f"{_GITHUB}/PowerShell/PowerShell/releases/download/v7.6.11", {
        "windows-x64": ("PowerShell-7.6.11-win-x64.zip", "6be9b24d7675e053209e4c7a388f01524d95c8eb083523b45ee40523d91a463a"),
    }, whole=True),
    # computer_use の操作プログラムを組み立てて動かす。長期サポート版で、2028-11-14 まで。ハッシュは公式の releases.json にある。
    "dotnet": Tool("10.0.405", "https://builds.dotnet.microsoft.com/dotnet/Sdk/10.0.405", {
        "windows-x64": ("dotnet-sdk-10.0.405-win-x64.zip",
                        "0f6f74b00a3a610520f722ae54ef00fdd5039df797eae23f42ed705a0d7d1567"
                        "59ca4aedbf888f5039d60d75e9a547e330e03e3f73a567a06c519fb09237c282"),
    }, whole=True, hash="sha512"),
    # computer_use の配信（WebRTC）に使う DLL。電子署名はない。ライセンスと更新の手順は docs/computer_use.md にある。
    "libdatachannel": Tool("0.25.1", f"{_GITHUB}/paullouisageneau/libdatachannel/releases/download/v0.25.1", {
        "windows-x64": ("libdatachannel-v0.25.1-windows-x64.zip", "561b77285cc2f248182611131fbeb5f7811ee881e39a80ef74e741ffc4e15d7b"),
    }, whole=True),
}
REQUIREMENTS = CODE / "runtime/cui/requirements.txt"
_CPU = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}
_NAMES = {"venv": "Python の仮想環境", "computer_use": "computer_use の操作プログラム"}
# ユーザーの設定で、入る場所や版が変わらないようにする。
_FOREIGN = "UV_", "PIP_", "PYTHON", "VIRTUAL_ENV", "CONDA_"
# .NET の CLI に、利用状況を送らせず、ユーザーの PATH と証明書を変えさせない。
_DOTNET = {"DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1", "DOTNET_ADD_GLOBAL_TOOLS_TO_PATH": "0", "DOTNET_GENERATE_ASPNET_CERTIFICATE": "0"}


def _machine() -> str:
    return f"{platform.NAME}-{_CPU.get(machine().lower(), machine())}"


def _wanted() -> dict[str, Tool]:
    """どのホストでも使うもの。"""
    return {name: tool for name, tool in TOOLS.items() if _machine() in tool.files and name not in tools.BUILT}


def _requirements() -> str:
    """仮想環境の版。入れるものの一覧の中身で決まる。"""
    return sha256("\n".join(REQUIREMENTS.read_text(encoding="utf-8").split()).encode()).hexdigest()[:16]


def _versions() -> dict[str, str]:
    """今のコードが求める版。"""
    found = {**{name: tool.version for name, tool in _wanted().items()}, "venv": _requirements()}
    return found | ({"dotnet": TOOLS["dotnet"].version, "computer_use": program.version(TOOLS["dotnet"].version), "libdatachannel": TOOLS["libdatachannel"].version} if _using() else {})


def _using() -> bool:
    """操作プログラムを組み立てたホストか。組み立てた後は、install も一緒に更新する。"""
    return "computer_use" in tools.installed()


def owned() -> bool:
    """env がこのコードの環境のものか。worktree のコードと、リンクで借りている環境からは書かない。"""
    return ENV.parent.samefile(HERE.root) and not (os.path.lexists(ENV) and platform.linked(ENV))


def examine() -> None:
    """install できない所なら、何も変えないうちに断る。"""
    if not owned():
        raise Fail("worktree 内や env がリンクの環境では install できません。env がリンクでない通常の作業コピーで実行してください")
    if not _machine() in TOOLS["uv"].files:
        raise Fail(f"この OS と CPU（{_machine()}）には、公式の配布物がそろっていません。何も変えていません")
    if sys.version_info[:2] != (3, 14):
        raise Fail(f"Python 3.14 で実行してください（今は {python_version()}）")


def lacking() -> list[str]:
    """今のコードが求めるものとの違い。status のためのもので、中身までは調べない。"""
    found, short = tools.installed(), list[str]()
    for name, version in _versions().items():
        label, now = _NAMES.get(name, name), found.get(name, {}).get("version")
        if now is None or not (tools.PYTHON if name == "venv" else ENV / name / now / tools.file(name)).exists():
            short.append(f"{label} がない")
        elif now != version:
            short.append(f"{label} のパッケージ構成が異なる" if name == "venv" else f"{label} が古い" if name == "computer_use" else f"{label} {now} → {version}")
    return short


# --- 確かめる ---

def _digest(folder: Path) -> str:
    """中の名前・中身・実行の許可・リンク先から決まる値。Python が後から作る __pycache__ は含めない。"""
    found = sha256()
    for place, folders, files in os.walk(folder):
        links = [name for name in folders if Path(place, name).is_symlink()]
        folders[:] = sorted(name for name in folders if name != "__pycache__" and name not in links)
        for path in (Path(place, name) for name in sorted([*files, *links])):
            if path.is_symlink():
                body = f"link {os.readlink(path)}"
            else:
                with path.open("rb") as file:
                    body = f"{path.stat().st_mode & 0o100:o} {file_digest(file, 'sha256').hexdigest()}"
            found.update(f"{path.relative_to(folder).as_posix()}\0{body}\0".encode("utf-8", "surrogateescape"))
    return found.hexdigest()


def _sound(name: str, folder: Path, version: str) -> bool:
    """入れたときのままか。仮想環境は、元の Python が消えると中身が同じでも動かないので、動かしてみる。"""
    entry = tools.installed().get(name)
    if not entry or entry["version"] != version or not folder.is_dir() or _digest(folder) != entry["digest"]:
        return False
    return name != "venv" or not _broken(folder)


def _python(folder: Path) -> Path:
    return folder / tools.PYTHON.relative_to(VENV)


def _broken(folder: Path) -> str:
    """folder の仮想環境が動かない理由。動けば空。"""
    try:
        code, output = run([str(_python(folder)), "-I", "-B", "-c", "import sys, prompt_toolkit, rich, markdown_it; sys.exit(sys.version_info[:2] != (3, 14))"],
                           timeout=60)
    except (OSError, Fail) as error:
        return str(error)
    return tail(output) or "Python 3.14 ではありません" if code else ""


# --- 取って置く ---

def _unpack(tool: Tool, packed: Path, name: str, folder: Path) -> None:
    """配布物から、使うものだけを folder に出す。"""
    program = tools.file(name)

    def take(source: IO[bytes] | None) -> None:
        assert source is not None
        with source, (folder / program).open("wb") as target:
            copyfileobj(source, target)

    def one(names: list[str]) -> str:
        [found] = [each for each in names if PurePosixPath(each).name == program]
        return found

    folder.mkdir()
    if tool.whole:
        with ZipFile(packed) if packed.suffix == ".zip" else tarfile.open(packed) as archive:
            archive.extractall(folder)
        if len(found := [*folder.iterdir()]) == 1:  # 全体が 1 つのフォルダに入っている書庫
            top = folder.with_name(f"{name}-top")
            move(found[0], top)
            folder.rmdir()
            move(top, folder)
    elif packed.suffix == ".zip":
        with ZipFile(packed) as archive:
            take(archive.open(one(archive.namelist())))
    elif packed.suffix == ".gz":
        with tarfile.open(packed) as bundle:
            take(bundle.extractfile(one(bundle.getnames())))
    else:
        take(packed.open("rb"))
    (folder / program).chmod(0o755)


def _fetch(name: str, tool: Tool, work: Path) -> Path:
    """取って、ハッシュと動くことを確かめたフォルダ。"""
    file, digest = tool.files[_machine()]
    packed, folder = work / f"packed-{file}", work / name
    try:
        with urlopen(f"{tool.url}/{file}", timeout=60, context=certificates()) as source, packed.open("wb") as target:
            copyfileobj(source, target)
    except OSError as error:
        raise Fail(f"{name} {tool.version} を取得できません。使用中の版は変えていません。ネットワーク接続を確認してから、もう一度実行してください\n{error}") from None
    with packed.open("rb") as body:
        if file_digest(body, tool.hash).hexdigest() != digest:
            raise Fail(f"{name} {tool.version} の {tool.hash.upper().replace('SHA', 'SHA-')} が一致しないため、取得したファイルは使いません。配布元と指定した版を確認してから、もう一度実行してください")
    _unpack(tool, packed, name, folder)
    entry = folder / tools.file(name)
    library = entry.suffix == ".dll"  # 実行できないので、読み込めるかを見る。
    args = [sys.executable, "-I", "-c", "import ctypes, sys; ctypes.CDLL(sys.argv[1])", str(entry)] if library else [str(entry), "--version"]
    code, output = run(args, timeout=60, env={**os.environ, **_DOTNET, "DOTNET_CLI_HOME": str(work)})
    if code or not library and tool.version not in output:
        raise Fail(f"{name} {tool.version} が動きません（終了コード {code}）\n{tail(output)}")
    return folder


def _build(uv: Path, work: Path) -> Path:
    """uv で作り、動くことを確かめた仮想環境。作った後に移せるように relocatable にする。"""
    folder = work / "venv"
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(_FOREIGN)}
    env |= {"UV_PYTHON_DOWNLOADS": "never", "UV_CACHE_DIR": str(work / "cache")}
    base = str(getattr(sys, "_base_executable"))  # ユーザーが別の仮想環境の中から打っても、元の Python を使う。
    for args in (["venv", "--no-project", "--relocatable", "--python", base, str(folder)],
                 # -B で動かす cui が毎回読み直さずに済むように、先にコンパイルする。
                 ["pip", "install", "--python", str(_python(folder)), "--require-hashes", "--only-binary", ":all:", "--compile-bytecode",
                  "-r", str(REQUIREMENTS)]):
        code, output = run([str(uv), "--no-config", "--no-progress", *args], timeout=600, env=env)
        if code:
            raise Fail(f"Python の仮想環境を作れません。原因を直して sagisysctl install を再実行してください\n{tail(output)}")
    if why := _broken(folder):
        raise Fail(f"作成した Python の仮想環境が動かないため、入れ替えていません。原因を直して sagisysctl install を再実行してください\n{why}")
    return folder


def _compile(dotnet: Path, work: Path) -> Path:
    """操作プログラムを組み立てたフォルダ。途中のものは、ソースの隣ではなく work に作る。"""
    folder = work / "computer_use"
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(("DOTNET_", "NUGET_", "MSBUILD"))}
    # SDK と NuGet は、取得した部品の控え・設定・一時フォルダーをユーザーの場所に残す。まとめて work に向け、一緒に消す。
    user = work / "user"
    user.mkdir()
    env |= {**_DOTNET, "DOTNET_CLI_HOME": str(work), "NUGET_PACKAGES": str(work / "nuget"), **dict.fromkeys(("APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(user))}
    code, output = run([str(dotnet), "publish", str(program.SOURCE / "computer_use.csproj"), "-c", "Release", "-o", str(folder),
                        "--artifacts-path", str(work / "build"), "--disable-build-servers", "-nologo", "-v", "q"], timeout=300, env=env)
    if code:
        raise Fail(f"computer_use の操作プログラムを組み立てられません。使用中の版は変えていません\n{tail(output)}")
    if f"../dotnet/{dotnet.parent.name}".encode() not in (folder / tools.file("computer_use")).read_bytes().replace(b"\\", b"/"):
        raise Fail("computer_use の操作プログラムに .NET の場所が書き込まれていません。使用中の版は変えていません")  # ユーザーの PC に .NET があると、動いてしまい気づけない。
    return folder


def _place(fresh: Path, folder: Path) -> None:
    folder.parent.mkdir(exist_ok=True)
    try:
        swap(fresh, folder)
    except PermissionError:
        raise Fail(f"{folder.relative_to(ENV)} は使用中のため、置き換えられません。sagisysctl stop の後に、もう一度 install を実行してください") from None


@contextmanager
def _alone() -> Iterator[None]:
    """ほかの install が動いていれば BlockingIOError。"""
    lock = platform.hold(ENV)
    try:
        yield
    finally:
        os.close(lock)


@contextmanager
def _working() -> Iterator[Path]:
    """作る間に使う一時の場所。失敗したら Fail にし、使っていたものは前のまま。"""
    try:
        with _alone(), TemporaryDirectory(prefix="new-", dir=ENV, ignore_cleanup_errors=True) as folder:
            yield Path(folder)
    except BlockingIOError:
        raise Fail("別のコマンドが実行環境を準備しています。終わってから、もう一度実行してください") from None
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        raise Fail(f"実行環境の準備に失敗しました。次のエラーを解消してから、もう一度実行してください\n{type(error).__name__}: {error}") from None


_Installed = dict[str, dict[str, str]]


def _record(found: _Installed) -> None:
    if found != tools.installed():
        write(INSTALLED, json.dumps(found, indent=1).encode())


def _equip(name: str, tool: Tool, found: _Installed, work: Path) -> list[str]:
    place = ENV / name / tool.version
    if _sound(name, place, tool.version):
        return []
    print(f"{name} {tool.version} を取得しています", flush=True)
    fresh = _fetch(name, tool, work)
    found[name] = {"version": tool.version, "digest": _digest(fresh)}
    _place(fresh, place)
    return [f"{name} {tool.version}"]


def _develop(found: _Installed, work: Path) -> list[str]:
    """操作プログラムと SDK。ソースが変わったときだけ組み立てる。"""
    tool = TOOLS["dotnet"]
    version = program.version(tool.version)
    changed, place = _equip("dotnet", tool, found, work), ENV / "computer_use" / version
    if not _sound("computer_use", place, version):
        print(f"{_NAMES['computer_use']}を組み立てています", flush=True)
        fresh = _compile(ENV / "dotnet" / tool.version / tools.file("dotnet"), work)
        found["computer_use"] = {"version": version, "digest": _digest(fresh)}
        _place(fresh, place)
        changed.append(_NAMES["computer_use"])
    return changed + _stream(found, work)


def _stream(found: _Installed, work: Path) -> list[str]:
    """配信の部品。なくてもアプリは操作できるので、そろわなければ知らせるだけにする。操作プログラムは installed.json で探すので、消しておけば配信だけを断る。"""
    try:
        return _equip("libdatachannel", TOOLS["libdatachannel"], found, work)
    except (Fail, OSError) as error:
        found.pop("libdatachannel", None)
        print(f"配信（/streaming）の部品をそろえられませんでした。アプリの操作はそのまま使えます。Microsoft Visual C++ 再頒布可能パッケージ（x64）がなければ入れ、原因を直してから、もう一度実行してください\n{error}", file=sys.stderr, flush=True)
        return []


def develop() -> list[str]:
    """操作プログラムと SDK だけをそろえ、入れたものを返す。動いているランタイムは、次の再起動まで前のものを使う。"""
    with _working() as work:
        found = tools.installed()
        changed = _develop(found, work)
        _record(found)
        return changed


def supply(running: bool) -> tuple[list[str], bool]:
    """足りないもの、壊れたもの、版の違うものだけを入れ直す。

    入れたものと、稼働中（running）のため替えなかった仮想環境があるかを返す。
    """
    with _working() as work:
        found, held = tools.installed(), False
        changed = [each for name, tool in _wanted().items() for each in _equip(name, tool, found, work)]
        if not _sound("venv", VENV, _requirements()):
            if running and VENV.exists():
                held = True
            else:
                print("Python の仮想環境を作っています", flush=True)
                fresh = _build(ENV / "uv" / TOOLS["uv"].version / tools.file("uv"), work)
                found["venv"] = {"version": _requirements(), "digest": _digest(fresh)}
                _place(fresh, VENV)
                changed.append(_NAMES["venv"])
        if _using():
            changed += _develop(found, work)
        _record({name: entry for name, entry in found.items() if name in _versions()})
        return changed, held


def tidy() -> None:
    """使わなくなった版と、途中で止まった install の残りを消す。前のコマンドがすべて終わっている、常駐の起動の前に呼ぶ。"""
    found = tools.installed()
    if not owned() or not found:
        return
    try:
        with _alone():
            # computer_use の Child Session は、常駐を止めても前の版で動き続ける。使用中の版と、それを動かす .NET は残し、次の起動で消す。
            # 前に消し残した new-* と名前が重なったときも、ここでやめる。片付けの失敗で、常駐の起動は止めない。
            with suppress(OSError):
                for name in (*tools.PROGRAMS, *reversed(tools.BUILT)):
                    for place in (ENV / name).glob("*"):
                        if place.name != found.get(name, {}).get("version"):
                            place.rename(ENV / f"new-{name}-{place.name}")
            for place in ENV.glob("new-*"):
                rmtree(place, ignore_errors=True)
    except BlockingIOError:
        pass  # install が置いている途中。次の起動で消す。

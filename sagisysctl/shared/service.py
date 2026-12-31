"""Linux と macOS の常駐の入口。環境変数を整え、ランタイムをこのプロセスのまま動かす。

ランタイムの再起動もこのファイルから始まるので、控えた環境変数と GitHub の認証の変更はそのときに効く。
"""
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path[0] = str(Path(__file__).resolve().parents[2])
from sagisysctl.shared import common, env as supplies


def note(text: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}", flush=True)


def rotate() -> None:
    """1 MB を超えていたら、1 つ前の分だけを残して書き始める。"""
    if not common.LOG.exists() or common.LOG.stat().st_size <= 1_000_000:
        return
    os.replace(common.LOG, common.LOG.with_suffix(".old.log"))
    fresh = os.open(common.LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    for stream in (1, 2):
        os.dup2(fresh, stream)
    os.close(fresh)


def main() -> int:
    rotate()
    if sys.platform == "linux":  # systemd から受け継ぐ環境変数は、会話のコマンドに渡さない。
        home = os.environ["HOME"]
        os.environ.clear()
        os.environ["HOME"] = home
    try:
        env = common.environment() | common.state()["environment"]
    except (common.Fail, KeyError) as error:
        note(f"始められません: {error if isinstance(error, common.Fail) else '環境変数の控えがありません。sagisysctl install で登録してください'}")
        return 1
    os.environ.clear()
    os.environ.update(env)
    supplies.tidy()
    from runtime.main import main as runtime

    note(f"ランタイムを始めます（PID {os.getpid()}）")
    code = runtime(sys.argv[1:])
    note(f"ランタイムが終わりました（終了コード {code}）")
    return code


if __name__ == "__main__":
    sys.exit(main())

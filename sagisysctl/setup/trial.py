"""設置の後の試し。統括に小さな作業を 1 件頼み、ワーカー・レビュワー・PR・報告まで進むかを外から見る。"""
import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from runtime.client import call
from runtime.config import HERE


def api(method: str, path: str, body: object = None) -> Any:
    code, data = call(HERE.api, method, path, json.dumps(body).encode() if body else b"")
    if code >= 400:
        raise OSError(f"{path} を使えません（{code}）")
    return json.loads(data)


def _tasks() -> list[dict[str, Any]]:
    found = api("GET", "/tasks")
    return found if isinstance(found, list) else []


def _begin(request: str) -> dict[str, Any]:
    found = api("GET", "/supervisor")
    if not isinstance(found, dict) or not found.get("front_running"):
        raise OSError("統括が動いていません。sagisysctl status を見てください")
    known = [task["number"] for task in _tasks()]
    api("POST", f"/conversations/{found['front']}/messages", {"text": request})
    print(f"統括（{found['front']}）に、小さな作業を 1 件頼みました")
    return {"supervisor": found["front"], "known": known, "at": time.time()}


def trial(request: Path, anew: bool) -> int:
    """様子を見るだけなので、途中で閉じても作業は続く。もう一度打つと、続きを見る。"""
    path = HERE.data / "trial.json"
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if anew or not saved:
        saved = _begin(request.read_text(encoding="utf-8"))
        path.write_text(json.dumps(saved), encoding="utf-8")
    print("進捗を表示します。Ctrl+C で表示を閉じても作業は続きます。--new を付けずに再実行すると続きを確認できます")
    marks = dict.fromkeys(("タスク", "ワーカー", "レビュワー", "PR", "報告", "完了"), False)
    deadline = time.monotonic() + 45 * 60
    while time.monotonic() < deadline:
        task = next((task for task in _tasks() if task["number"] not in saved["known"]), None)
        if task:
            number, work = task["number"], task.get("work") or {}
            talks = api("GET", "/conversations")
            roles = {talk["role"] for talk in talks if talk["number"] == number} if isinstance(talks, list) else set()
            found = {
                "タスク": True, "ワーカー": "worker" in roles, "レビュワー": "reviewer" in roles, "PR": bool(work.get("pull_requests")),
                "報告": bool(task.get("report")), "完了": bool(task.get("completed")),
            }
            for name, done in found.items():
                if done and not marks[name]:
                    marks[name] = True
                    print(f"  OK {name}（{number}）" if name == "タスク" else f"  OK {name}")
            if work.get("question"):
                print("  統括か本人の判断を待っています")
                break
            if task.get("completed"):
                break
        time.sleep(10)
    missing = [name for name, done in marks.items() if not done]
    print("結果: 小さな作業を最後まで終えました" if not missing else f"未確認の項目: {'・'.join(missing)}")
    return 1 if missing else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("request", type=Path)
    parser.add_argument("--new", action="store_true")
    args = parser.parse_args()
    try:
        sys.exit(trial(args.request, args.new))
    except OSError as error:
        sys.exit(str(error))

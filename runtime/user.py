"""連携先の GitHub の login とプロフィール画像。Web UI でユーザーを表すためだけに使い、AI に渡す文・会話の記録・権限には使わない。

問い合わせるのは起動ごとに 1 回だけで、結果を次の起動まで使えるように 1 つのファイルに残す。
どの時点でも、登録した認証と同じアカウントのものだけを出す（再起動の前に登録を別のアカウントに替えたときも）。
"""
import json
import os
import re
from base64 import b64decode, b64encode
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Thread
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from . import github, platform
from .icon import Icon

if TYPE_CHECKING:
    from .config import Environment

_IMAGES = "avatars.githubusercontent.com"
_SIZE = 160  # px。画面では 30px で出す。
_LIMIT = 1 << 20  # 受け取る応答のバイト数
_WAIT = 15  # 秒
_FORMS = (  # 形式と、中身の始まりと終わり。終わりも見て、途中で切れたものを除く。
    ("image/png", b"\x89PNG\r\n\x1a\n", b"IEND\xaeB`\x82"), ("image/jpeg", b"\xff\xd8\xff", b"\xff\xd9"), ("image/gif", b"GIF8", b";"))


@dataclass(frozen=True)
class _Profile:
    id: str
    login: str
    icon: Icon | None = None


def _read(url: str, token: str = "") -> bytes:
    with github.fetch(url, token, timeout=_WAIT) as response:
        data = response.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        raise ValueError("応答が大きすぎます")
    return data


def _icon(data: bytes) -> Icon:
    for kind, head, tail in _FORMS:
        if data.startswith(head) and data.endswith(tail):
            return Icon(kind, data)
    raise ValueError("使える形式の画像ではありません")


def _picture(url: str) -> Icon:
    """token は付けない。"""
    found = urlsplit(url)
    if found.hostname != _IMAGES:
        raise ValueError("画像の配信元が違います")
    return _icon(_read(f"https://{_IMAGES}{found.path}?{found.query}&s={_SIZE}"))


def _profile(found: dict[str, Any], icon: Icon | None = None) -> _Profile:
    if not re.fullmatch(r"[\w-]{1,39}", found["login"], re.ASCII):
        raise ValueError("login の形が違います")
    return _Profile(str(int(found["id"])), found["login"], icon)


class User:
    def __init__(self, place: "Environment | None") -> None:
        self._place = place
        self._profile: _Profile | None = None

    def start(self) -> None:
        """ランタイムの起動時に一度だけ呼ぶ。問い合わせを待たずに戻る。"""
        if place := self._place:
            file = place.runtime / "user/github.json"
            with suppress(OSError, ValueError, LookupError, TypeError):
                saved = json.loads(file.read_bytes())
                self._profile = _profile(saved, _icon(b64decode(saved["icon"])) if saved["icon"] else None)
            if github.account(place):
                Thread(target=self._update, args=(file, github.token(place)), daemon=True).start()

    def _update(self, file: Path, token: str) -> None:
        with suppress(Exception):  # 名前と画像が新しくならないだけにする。例外の文には token が入り得るので、出さない。
            before = self._profile
            found = json.loads(_read(github.USER, token))
            fresh = _profile(found)
            if before and before.id == fresh.id:
                fresh = replace(fresh, icon=before.icon)
            self._profile = fresh  # 画像を待たずに名前を出す。
            with suppress(Exception):
                self._profile = fresh = replace(fresh, icon=_picture(found["avatar_url"]))
            if fresh != before:
                self._save(file, fresh)

    def _save(self, file: Path, profile: _Profile) -> None:
        icon = b64encode(profile.icon.data).decode() if profile.icon else None
        file.parent.mkdir(mode=0o700, exist_ok=True)
        draft = file.with_name(f"{file.name}.new")
        draft.unlink(missing_ok=True)  # 前に途中で止まった残り
        with open(platform.create_private(draft), "w", encoding="utf-8") as stream:
            json.dump(dict(id=profile.id, login=profile.login, icon=icon), stream)
        os.replace(draft, file)

    def _shown(self) -> _Profile | None:
        found = self._profile
        return found if found and self._place and found.id == github.account(self._place) else None

    def listing(self) -> dict[str, object] | None:
        """画面に渡すもの。連携していないか、今の認証のアカウントのものと確かめられなければ None。"""
        found = self._shown()
        return dict(login=found.login, icon=found.icon.version if found.icon else None) if found else None

    def icon(self) -> dict[str, object]:
        found = self._shown()
        if not found or not found.icon:
            raise KeyError("icon")
        return found.icon.answer()

"""AI 用の GitHub の認証（secrets/gh/）の読み取りと、GitHub への問い合わせ。登録と更新は sagisysctl/shared/github.py。"""
import re
import ssl
from http.client import HTTPResponse
from typing import TYPE_CHECKING, cast
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from . import platform

if TYPE_CHECKING:
    from pathlib import Path

    from .config import Environment

USER = "https://api.github.com/user"
UNSET = "unregistered"  # 認証を登録する前に、token とユーザー名の代わりに置く値


def _find(path: "Path", pattern: str) -> str:
    try:
        found = re.search(pattern, path.read_text(encoding="utf-8"), re.MULTILINE)
    except (OSError, ValueError):
        return ""
    return found[1] if found else ""


def token(place: "Environment") -> str:
    """登録した token。登録前は UNSET、読めなければ空。"""
    return _find(place.github / "hosts.yml", r"^ {4}oauth_token: (\S+)$")


def account(place: "Environment") -> str:
    """登録のときに GitHub で確かめた、token の持ち主の数値 ID。登録前か、読めなければ空。"""
    return _find(place.github / "gitconfig", r"^\temail = (\d+)\+") if token(place) not in ("", UNSET) else ""


def certificates() -> ssl.SSLContext:
    """HTTPS の相手を確かめるもの。"""
    context = ssl.create_default_context()
    if platform.CERTIFICATES:
        context.load_verify_locations(platform.CERTIFICATES)
    return context


class _Direct(HTTPRedirectHandler):
    """転送に従わない。従うと、token を転送先にも送る。"""

    def redirect_request(self, *_: object) -> None:
        return None


def fetch(url: str, token: str = "", *, timeout: float = 30) -> HTTPResponse:
    """失敗は OSError など。token は GitHub の API だけに付ける。"""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"} if token else {}
    opener = build_opener(_Direct, HTTPSHandler(context=certificates()))
    return cast(HTTPResponse, opener.open(Request(url, headers=headers), timeout=timeout))

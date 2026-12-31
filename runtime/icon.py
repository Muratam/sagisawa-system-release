"""画面に出すアイコンの画像。パートナーとユーザーに共通の、版と API の応答の形。"""
from base64 import b64encode
from dataclasses import dataclass
from hashlib import sha256


@dataclass(frozen=True)
class Icon:
    type: str
    data: bytes

    @property
    def version(self) -> str:
        return sha256(self.data).hexdigest()[:16]

    def answer(self) -> dict[str, object]:
        return dict(type=self.type, data=b64encode(self.data).decode())

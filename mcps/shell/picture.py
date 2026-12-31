from typing import NamedTuple


class Picture(NamedTuple):
    """画像を返すツールの結果。再読込の前後の関数が同じ型を使うため、implementation.py と分ける。"""

    note: dict[str, object]  # 先頭に置く JSON の説明
    type: str  # image/png など
    data: bytes

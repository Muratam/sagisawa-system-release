"""つないだ別のホストの Windows のアプリの操作。送るのは computer_use を割り当てた会話だけで、送る側の api/routes.py が確かめる。

受ける側は、設定で受け付けるとした相手からだけ、操作プログラムに渡す（runtime/computer_use/__init__.py）。
"""
from runtime.chrome import DRIVERS
from runtime.computer_use.texts import OLD, UNSURE
from .drive import Drive


class ComputerUse(Drive):
    name, place = "computer_use", "computer-use"
    old, unsure = OLD, UNSURE
    roles = list(DRIVERS)

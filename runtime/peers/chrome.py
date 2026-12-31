"""つないだ別のホストの Chrome の操作。"""
from runtime.chrome.texts import OLD, UNSURE
from .drive import Drive


class Chrome(Drive):
    name = "chrome"
    old, unsure = OLD, UNSURE
    roles = ["chat"]

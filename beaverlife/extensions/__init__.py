"""Built-in beaverlife extensions."""

from beaverlife.core.kernel import Kernel
from beaverlife.extensions.views.search import SearchView
from beaverlife.extensions.wechat.live import WechatLiveToL0, WechatLiveToL1
from beaverlife.extensions.wechat.to_l0 import WechatToL0
from beaverlife.extensions.wechat.to_l1 import WechatToL1


def register_builtin_extensions(kernel: Kernel) -> None:
    kernel.register(WechatToL0())
    kernel.register(WechatToL1())
    kernel.register(WechatLiveToL0())
    kernel.register(WechatLiveToL1())
    kernel.register(SearchView())

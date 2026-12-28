"""Built-in beaverlife extensions."""

from beaverlife.core.kernel import Kernel
from beaverlife.extensions.apple_mail import AppleMailToL0, AppleMailToL1
from beaverlife.extensions.imessage import IMessageToL0, IMessageToL1
from beaverlife.extensions.immich import ImmichToL0, ImmichToL1
from beaverlife.extensions.pi import PiToL0, PiToL1
from beaverlife.extensions.rss import RssToL0, RssToL1
from beaverlife.extensions.views.search import SearchView
from beaverlife.extensions.web import WebToL0, WebToL1
from beaverlife.extensions.wechat.to_l0 import WechatToL0
from beaverlife.extensions.wechat.to_l1 import WechatToL1


def register_builtin_extensions(kernel: Kernel) -> None:
    kernel.register(AppleMailToL0())
    kernel.register(AppleMailToL1())
    kernel.register(IMessageToL0())
    kernel.register(IMessageToL1())
    kernel.register(ImmichToL0())
    kernel.register(ImmichToL1())
    kernel.register(PiToL0())
    kernel.register(PiToL1())
    kernel.register(RssToL0())
    kernel.register(RssToL1())
    kernel.register(WebToL0())
    kernel.register(WebToL1())
    kernel.register(WechatToL0())
    kernel.register(WechatToL1())
    kernel.register(SearchView())

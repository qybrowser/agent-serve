"""Shops bound to a real platform seller (synced from 闲鱼/拼多多 by hlxc_mgr or agent_eshop).

Their orders are copies of real platform orders. The demo order tools only change this database, so
cancelling or refunding here would tell a buyer something that never happened on the platform.
Until a real platform adapter exists, order writes are disabled for these shops; reads stay available.
"""

from fastapi import HTTPException

from app.models import ChannelAccount

REAL_PLATFORMS = {"XIANYU", "PINDUODUO"}
ORDER_WRITE_TOOLS = {"cancel_order", "apply_refund"}
BLOCKED_CODE = "SYNCED_SHOP_ORDER_WRITE_DISABLED"
BLOCKED_MESSAGE = "该店铺订单同步自真实平台，系统内取消订单和退款已禁用，请在平台后台处理"


def is_synced_shop(account: ChannelAccount | None) -> bool:
    """A real seller id means real orders; demo shops use ids such as mock-pdd-shop-001."""
    if not account or account.platform_code not in REAL_PLATFORMS:
        return False
    seller = (account.external_account_id or "").strip()
    return bool(seller) and not seller.lower().startswith("mock-")


def guard_order_write(db, account_id: int) -> None:
    if is_synced_shop(db.get(ChannelAccount, account_id)):
        raise HTTPException(409, BLOCKED_MESSAGE)

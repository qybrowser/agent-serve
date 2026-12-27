"""Shop, product and order sync for external automation (hlxc_mgr 电商商品同步).

Platform-neutral successors of the Goofish-only endpoints in integrations.py, which stay as they are.
All calls authenticate with an administrator API Key (X-API-Key), like the other integration routes.
"""
import hashlib
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.integrations import _api_key_owner
from app.core.database import get_db
from app.models import ChannelAccount, EshopCustomer, EshopOrder, EshopProduct, ExternalCustomerIdentity, User
from app.services.accounts import require_account

router = APIRouter(tags=["integrations"])

SYNC_PLATFORMS = {"XIANYU", "PINDUODUO"}
ORDER_STATUS = {"UNPAID", "PAID", "SHIPPED", "DELIVERED", "COMPLETED", "CLOSED"}
SHIPPING_STATUS = {"PENDING", "SHIPPED", "DELIVERED"}
REFUND_STATUS = {"NONE", "REQUESTED", "REFUNDED", "REJECTED"}
UNLINKED = "__unlinked__"


class ShopInput(BaseModel):
    platform_code: str = Field(min_length=1, max_length=32)
    external_account_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)


class ProductInput(BaseModel):
    sku: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=255)
    price: str = Field(min_length=1, max_length=32)
    inventory: int | None = Field(default=None, ge=0, le=10_000_000)
    description: str = Field(default="", max_length=4000)


class ProductSnapshotInput(BaseModel):
    platform_code: str = Field(min_length=1, max_length=32)
    external_account_id: str = Field(min_length=1, max_length=128)
    products: list[ProductInput] = Field(max_length=5000)
    complete: bool = False


class OrderInput(BaseModel):
    order_id: str = Field(min_length=1, max_length=128)
    product_sku: str = Field(default="", max_length=128)
    quantity: int = Field(default=1, ge=1, le=100000)
    amount: str = Field(min_length=1, max_length=32)
    status: str
    shipping_status: str = "PENDING"
    refund_status: str = "NONE"
    carrier: str = Field(default="", max_length=64)
    tracking_number: str = Field(default="", max_length=128)
    created_at: datetime | None = None
    # Platform buyer id, when the platform shows it (Xianyu does, PDD does not). Orders without it
    # belong to the account's unlinked-buyer customer until a chat links the order to a buyer.
    buyer_external_id: str = Field(default="", max_length=128)
    buyer_name: str = Field(default="", max_length=128)


class OrderBatchInput(BaseModel):
    platform_code: str = Field(min_length=1, max_length=32)
    external_account_id: str = Field(min_length=1, max_length=128)
    orders: list[OrderInput] = Field(max_length=2000)


def _platform(code: str) -> str:
    code = code.strip().upper()
    if code not in SYNC_PLATFORMS:
        raise HTTPException(422, "仅支持同步闲鱼和拼多多")
    return code


def _account(db: Session, owner: User, platform: str, seller_id: str) -> ChannelAccount:
    rows = db.scalars(select(ChannelAccount).where(ChannelAccount.platform_code == platform,
        ChannelAccount.external_account_id == seller_id.strip(), ChannelAccount.active.is_(True))).all()
    if len(rows) != 1:
        raise HTTPException(404, "未找到唯一的接入账号，请先同步店铺")
    return require_account(db, rows[0].id, owner, commerce=True)


def _money(value: str, what: str) -> Decimal:
    try:
        amount = Decimal(str(value).replace("¥", "").replace(",", "").strip())
    except InvalidOperation as exc:
        raise HTTPException(422, f"{what} 金额格式无效") from exc
    if not amount.is_finite() or amount < 0 or amount >= 10 ** 10:
        raise HTTPException(422, f"{what} 金额超出范围")
    return amount.quantize(Decimal("0.01"))


def _customer(db: Session, owner: User, account: ChannelAccount, external_id: str, name: str) -> User:
    """Same identity mapping the chat endpoint uses, so a synced buyer is the person who later chats."""
    identity = db.scalar(select(ExternalCustomerIdentity).where(
        ExternalCustomerIdentity.account_id == account.id, ExternalCustomerIdentity.external_user_id == external_id))
    if identity:
        customer = db.get(User, identity.user_id)
        if not customer or customer.tenant_id != owner.tenant_id:
            raise HTTPException(409, "已映射的客户身份不可用")
        return customer
    prefix = "xianyu" if account.platform_code == "XIANYU" else account.platform_code.lower()
    digest = hashlib.sha256(f"{account.id}:{external_id}".encode("utf-8")).hexdigest()[:36]
    username = f"{prefix}-{account.id}-{digest}"
    customer = db.scalar(select(User).where(User.username == username))
    if not customer:
        customer = User(tenant_id=owner.tenant_id, kind="CUSTOMER", user_type="C", role="CUSTOMER",
                        username=username, display_name=(name or external_id)[:128])
        db.add(customer)
        db.flush()
    if customer.kind != "CUSTOMER" or customer.user_type != "C":
        raise HTTPException(409, "客户用户名已被非客户账号占用")
    db.add(ExternalCustomerIdentity(account_id=account.id, external_user_id=external_id, user_id=customer.id))
    if not db.scalar(select(EshopCustomer).where(EshopCustomer.account_id == account.id,
                                                 EshopCustomer.user_id == customer.id)):
        db.add(EshopCustomer(tenant_id=owner.tenant_id, account_id=account.id, user_id=customer.id,
                             name=(name or external_id)[:128]))
    db.flush()
    return customer


@router.post("/api/integration/sync/shop")
def sync_shop(body: ShopInput, x_api_key: str = Header(default="", alias="X-API-Key"),
              db: Session = Depends(get_db)):
    _, owner = _api_key_owner(x_api_key, db)
    platform = _platform(body.platform_code)
    seller_id, name = body.external_account_id.strip(), body.name.strip()
    if not seller_id or not name:
        raise HTTPException(422, "卖家账号 ID 和店铺名称不能为空")
    rows = db.scalars(select(ChannelAccount).where(ChannelAccount.platform_code == platform,
                                                   ChannelAccount.external_account_id == seller_id)).all()
    if len(rows) > 1:
        raise HTTPException(409, "卖家账号 ID 重复，无法确定接入账号")
    created = not rows
    if rows:
        account = rows[0]
        if account.active:
            require_account(db, account.id, owner)
        account.active, account.commerce_enabled = True, True
    else:
        account = ChannelAccount(platform_code=platform, name=name, external_account_id=seller_id,
                                 category="ECOMMERCE", commerce_enabled=True, active=True)
        db.add(account)
    # Names are unique per platform; a shop renamed to a name already in use keeps its old name.
    clash = db.scalar(select(ChannelAccount).where(ChannelAccount.platform_code == platform,
                                                   ChannelAccount.name == name))
    if not clash or clash is account:
        account.name = name
    elif created:
        account.name = f"{name}（{seller_id}）"[:128]
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "接入账号名称已存在，请先在客服系统处理重名账号") from exc
    db.refresh(account)
    return {"success": True, "data": {"id": account.id, "platform_code": platform, "name": account.name,
                                      "external_account_id": seller_id, "created": created}}


@router.post("/api/integration/sync/products")
def sync_products(body: ProductSnapshotInput, x_api_key: str = Header(default="", alias="X-API-Key"),
                  db: Session = Depends(get_db)):
    """A complete list of the shop's on-sale products: anything missing from it is marked OFF_SALE."""
    _, owner = _api_key_owner(x_api_key, db)
    if not body.complete:
        raise HTTPException(422, "商品快照不完整，拒绝更新商品下架状态")
    account = _account(db, owner, _platform(body.platform_code), body.external_account_id)
    incoming = {}
    for item in body.products:
        price = _money(item.price, f"商品 {item.sku}")
        if price <= 0:
            raise HTTPException(422, f"商品 {item.sku} 价格必须大于 0")
        incoming[item.sku.strip()] = (item, price)
    existing = {row.sku: row for row in db.scalars(select(EshopProduct).where(EshopProduct.account_id == account.id))}
    created = updated = off_sale = 0
    for sku, (item, price) in incoming.items():
        row = existing.get(sku)
        if row:
            updated += 1
        else:
            # Xianyu shows no stock: a new item starts at 1, later kept by hand as before.
            row = EshopProduct(tenant_id=owner.tenant_id, account_id=account.id, sku=sku, inventory=1, reserved=0)
            db.add(row)
            created += 1
        row.name, row.price, row.status = item.name.strip()[:255], price, "ON_SALE"
        if item.inventory is not None:
            row.inventory = item.inventory
        if item.description.strip():
            row.description = item.description.strip()
    for sku, row in existing.items():
        if sku not in incoming and row.status != "OFF_SALE":
            row.status = "OFF_SALE"
            off_sale += 1
    db.commit()
    return {"success": True, "data": {"account_id": account.id, "received": len(incoming), "created": created,
                                      "updated": updated, "marked_off_sale": off_sale}}


@router.post("/api/integration/sync/orders")
def sync_orders(body: OrderBatchInput, x_api_key: str = Header(default="", alias="X-API-Key"),
                db: Session = Depends(get_db)):
    """Insert or update recent orders. Orders absent from the batch are left untouched."""
    _, owner = _api_key_owner(x_api_key, db)
    account = _account(db, owner, _platform(body.platform_code), body.external_account_id)
    created = updated = 0
    for item in body.orders:
        for field, allowed in (("status", ORDER_STATUS), ("shipping_status", SHIPPING_STATUS),
                               ("refund_status", REFUND_STATUS)):
            if getattr(item, field) not in allowed:
                raise HTTPException(422, f"订单 {item.order_id} 的 {field} 无效")
        amount = _money(item.amount, f"订单 {item.order_id}")
        buyer = item.buyer_external_id.strip() or UNLINKED
        customer = _customer(db, owner, account, buyer, item.buyer_name.strip() if buyer != UNLINKED else "未关联买家")
        row = db.scalar(select(EshopOrder).where(EshopOrder.account_id == account.id,
                                                 EshopOrder.order_id == item.order_id.strip()))
        if row:
            updated += 1
            if buyer != UNLINKED:
                row.user_id = customer.id
        else:
            row = EshopOrder(tenant_id=owner.tenant_id, account_id=account.id, order_id=item.order_id.strip(),
                             user_id=customer.id, receiver={}, stock_reserved=False)
            if item.created_at:
                row.created_at = item.created_at.astimezone(timezone.utc)
            db.add(row)
            created += 1
        row.product_sku = item.product_sku.strip()
        row.quantity, row.amount, row.status = item.quantity, amount, item.status
        row.shipping_status, row.refund_status = item.shipping_status, item.refund_status
        row.carrier, row.tracking_number = item.carrier.strip() or None, item.tracking_number.strip() or None
        row.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"success": True, "data": {"account_id": account.id, "received": len(body.orders),
                                      "created": created, "updated": updated}}

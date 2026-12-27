"""Concise factual replies. Values always come from the business adapter."""
from decimal import Decimal
from app.services.tracing import event, mark, active_trace


STATUS_LABELS = {"UNPAID": "待付款", "PAID": "已付款，待发货", "SHIPPED": "已发货",
    "DELIVERED": "已签收", "CANCELLED": "已取消", "REFUNDED": "已退款", "REFUNDING": "退款处理中",
    "PENDING": "待发货", "IN_TRANSIT": "运输中", "NONE": "暂无退款申请",
    "REQUESTED": "退款申请待审核", "APPROVED": "退款已批准", "REJECTED": "退款申请已拒绝",
    "RECEIVED": "退货已收到", "COMPLETED": "退款已完成", "SUCCESS": "成功",
    "ON_SALE": "在售", "OFF_SALE": "已下架", "SOLD_OUT": "已售罄", "DRAFT": "还没上架"}
FIELD_LABELS = {"status": "状态", "tracking_number": "运单号", "carrier": "承运商",
    "estimated_delivery": "预计送达", "name": "商品", "price": "价格", "inventory": "可售库存",
    "refund_status": "退款状态", "updated_at": "更新时间", "amount": "订单金额",
    "quantity": "数量", "product_sku": "SKU", "payment_status": "支付状态"}


def safe_facts(data):
    return {k: v for k, v in data.items() if k in FIELD_LABELS and v is not None}


def money(value) -> str:
    try:
        return f"¥{Decimal(str(value)):.2f}"
    except Exception:
        return f"¥{value}"


def yuan(value) -> str:
    """Price as a buyer says it: 59元, 59.9元."""
    try:
        d = Decimal(str(value)).quantize(Decimal("0.01"))
    except Exception:
        return f"{value}元"
    return f"{d:f}".rstrip("0").rstrip(".") + "元"


def label(value) -> str:
    return STATUS_LABELS.get(str(value), str(value))


def facts_reply(data):
    """The displayable facts as one plain sentence, in the order a buyer cares about."""
    f, parts = safe_facts(data), []
    if "name" in f and "price" not in f and "inventory" not in f:
        parts.append(f"商品是「{f['name']}」")
    if "status" in f:
        parts.append("目前" + label(f["status"]))
    if "payment_status" in f:
        parts.append("付款状态：" + label(f["payment_status"]))
    if "quantity" in f:
        parts.append(f"共 {f['quantity']} 件")
    if "amount" in f:
        parts.append("金额 " + money(f["amount"]))
    if "price" in f:
        parts.append("售价 " + money(f["price"]))
    if "inventory" in f:
        parts.append(f"现有 {f['inventory']} 件" if int(f["inventory"] or 0) > 0 else "暂时没货")
    if "tracking_number" in f:
        parts.append(f"{f.get('carrier', '')}运单号 {f['tracking_number']}")
    elif "carrier" in f:
        parts.append(f"由{f['carrier']}配送")
    if "estimated_delivery" in f:
        parts.append(f"预计 {str(f['estimated_delivery'])[:10]} 送达")
    if "refund_status" in f:
        parts.append(label(f["refund_status"]))
    return "，".join(parts) + "。" if parts else ""


def refund_reply(order_id: str, data: dict) -> str:
    status = data.get("refund_status")
    if status in ("COMPLETED", "REFUNDED"):
        detail = "退款已完成。"
    elif status == "REQUESTED":
        detail = "退款尚未完成，申请正在等待审核。"
    elif status == "APPROVED":
        detail = "退款尚未完成，申请已获批准。"
    elif status == "RECEIVED":
        detail = "退款尚未完成，退货已收到。"
    elif status == "REJECTED":
        detail = "退款申请已被拒绝，没有完成退款。"
    elif status == "NONE":
        detail = "目前没有退款申请，也没有完成退款。"
    else:
        detail = "暂时确认不了退款进度，需要的话回复“人工”，我请人工客服帮您查。"
    return f"订单 {order_id}：{detail}"


def product_reply(decision, context, call):
    sku = decision.product_sku
    if not sku:
        result = call("search_products", decision.product_query) if decision.product_query else None
        candidates = result.get("data", {}).get("products", []) if result else context["confirmed_products"]
        more = result.get("data", {}).get("has_more", False) if result else False
        if not candidates:
            mark(outcome='CLARIFY')
            event('local.product_resolve', '商品搜索无匹配', input=decision.model_dump(), output={'products': [], 'needs_clarification': True})
            return "暂未找到这件商品，可以发一下更完整的商品名称或型号吗？", None
        if len(candidates) != 1 or more:
            mark(outcome='CLARIFY', used_context=not bool(decision.product_query))
            event('local.product_resolve', '商品存在多个候选，追问', input={'query': decision.product_query,
                  'candidates': candidates, 'from_context': result is None}, output={'needs_clarification': True})
            shown = candidates[:5]
            names = [p['name'] for p in shown]
            choices = "、".join(f"「{p['name']}」" + (f"（{p['sku']}）" if names.count(p['name']) > 1 else "")
                               for p in shown)
            return f"找到多件商品：{choices}，您想问的是哪一件呢？", None
        sku = candidates[0]["sku"]
        event('local.product_resolve', '唯一商品匹配', input={'candidates': candidates}, output={'sku': sku})
    result = call("get_inventory" if decision.product_field == "inventory" else "get_product", sku)
    data = result.get("data", {})
    name = data.get("name") or sku
    off = data.get("status") in ("OFF_SALE", "SOLD_OUT", "DRAFT")
    # The buyer already knows which item they mean (the chat was opened from it, or it was just
    # named): say 这款 instead of reading the long listing title back. Name it only after a search.
    linked = {str(p.get("sku")) for p in context.get("confirmed_products") or []}
    who = f"「{str(name)[:20]}」" if decision.product_query and str(sku) not in linked else "这款"
    stock = int(data.get("inventory") or 0) if data.get("inventory") is not None else None
    if decision.product_field == "price" and data.get("price") is not None:
        text = f"{who}{yuan(data['price'])}" + (f"，现在还有 {stock} 件" if stock and not off else "") + "。"
    elif decision.product_field == "inventory" and stock is not None:
        text = f"{who}还有 {stock} 件，可以直接拍。" if stock > 0 and not off else f"{who}暂时没货了。"
    else:
        text = f"「{name}」" + (facts_reply(data) or "的信息暂时没查到。")
    if off and decision.product_field != "info":
        text += "不过这件商品目前" + label(data["status"]) + "。"
    event('local.template', '商品回复模板', input={'field': decision.product_field, 'sku': sku, 'data': data},
        output={'content': text, 'bindings': {'name': 'business.data.name', 'price': 'business.data.price',
                                             'inventory': 'business.data.inventory'}},
        sources=[{'node_id': active_trace.get().last_business_node if active_trace.get() else None,
                  'fields': ['output.data.name', 'output.data.price', 'output.data.inventory']}])
    return text, safe_facts(data)

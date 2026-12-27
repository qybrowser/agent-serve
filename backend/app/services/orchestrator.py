import re
import time
import uuid
from typing import Callable
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.config.settings import settings
from app.services.ai_settings import ai_config, unpin
from app.models import AuditLog, Conversation, User, Document, DocumentVersion, Message, PendingAction
from app.services.tracing import trace_scope, active_trace, active_node, event, step, mark, composition
from app.providers.business import business_tool
from app.providers.ai import ProviderError, chat
from app.services.knowledge import retrieve
from app.services.runtime_config import active_config_row, active_prompt_values
from app.services.routing import intent_for, route_question, order_id_from, product_id_from, latest_order_query, purchase_query_from
from app.services.business_reply import product_reply, facts_reply, refund_reply, safe_facts, STATUS_LABELS, money, yuan


GREETING = "您好，在的～商品、订单、物流、售后的问题都可以直接问我。"
SHIPPING_CUE = re.compile(r"发货|发出|寄出|快递|包邮|邮费|运费|几天到|多久到|什么时候到|哪天到")
PRESENCE = re.compile(r"在吗|在么|在嘛|在不在|有人吗|你好|您好|^hi$|^hello$", re.I)
BARGAIN = re.compile(r"便宜|优惠(?!券)|打折|折扣|打个折|少点|少一点|少些|讲价|砍价|议价|最低|再低|让点|抹零")
OVERVIEW = re.compile(r"商品信息|查询商品|查看商品")
PRODUCT_ANSWER = ("买家正在咨询这件商品：{name}。业务系统事实（实时）：{facts}。"
                  "只回答买家这一句问到的点，用一两句口语化的短句，像真人客服；不要复述商品标题，不要开场客套，"
                  "不要列出买家没问的信息。买家说法有误时直接给出正确信息（例如问“是304吗”而知识写316，就答“是316不锈钢的”）。"
                  "价格、库存只能用业务系统事实。知识片段和业务事实都没有的信息，只回复【知识不足】。")


def _greeting(conversation: Conversation, text: str, call) -> str:
    """"在吗" in a chat opened from a synced item (e.g. Xianyu) answers about that item."""
    sku = getattr(conversation, "product_sku", None)
    if not sku or not PRESENCE.search(text.strip()):
        return GREETING
    try:
        data = call("get_product", sku).get("data", {})
    except ProviderError:
        return GREETING
    name = str(data.get("name") or "").strip()[:60]
    if not name:
        return GREETING
    if data.get("status") == "ON_SALE" and int(data.get("inventory") or 0) > 0:
        return f"您好，在的～这款还在卖，{yuan(data.get('price'))}，有什么想了解的直接问我就行。"
    return "您好，在的～这款目前已下架或暂时没货，有其他需要可以直接问我。"


def _bargain(text: str, decision, context: dict, call) -> str | None:
    """"能便宜点吗" about a known item: answer it honestly, promise nothing, offer the owner."""
    if not BARGAIN.search(text) or decision.order_id or order_id_from(text):
        return None
    products = context.get("confirmed_products") or []
    sku = decision.product_sku or (products[0]["sku"] if len(products) == 1 else None)
    if not sku:
        return None
    data = call("get_product", sku).get("data", {})
    if data.get("price") is None:
        return None
    event('local.template', '议价回复模板', input={'sku': sku, 'price': data.get('price')}, output={'promise': None})
    return (f"这款现在{yuan(data['price'])}，价格我这边没法直接改哦。想再优惠一点的话回复“人工”，"
            "我请店主看看能不能给您让一点。")


def _presale_shipping(db: Session, conversation: Conversation, text: str, decision, context: dict, call):
    """"今天能发货吗" before buying: the shop has no shipping facts here, so a person answers it."""
    products = context.get("confirmed_products") or []
    if decision.order_id or len(products) != 1 or not SHIPPING_CUE.search(text) or order_id_from(text):
        return None
    if call("list_orders", "").get("data", {}).get("orders"):
        return None  # the buyer has orders: answer about those, not the item
    data = call("get_product", products[0]["sku"]).get("data", {})
    if data.get("status") == "ON_SALE" and int(data.get("inventory") or 0) > 0:
        line = "这款现在有货，"
    else:
        line = "这款目前已下架或暂时没货，"
    handoff(db, conversation, "Pre-sale shipping question needs the seller")
    return line + "具体什么时候发货我这边确认不了，已经帮您转给人工客服，请稍等一下哦。"


def handoff(db: Session, conversation: Conversation, reason: str) -> str:
    conversation.status = "WAITING_USER"
    conversation.handoff_reason = reason[:255]
    conversation.current_agent_id = None
    db.add(AuditLog(tenant_id=conversation.tenant_id, actor="system", action="handoff",
                    target=f"conversation:{conversation.id}", detail={"reason": reason},
                    trace_id=active_trace.get().trace_id if active_trace.get() else None))
    event('local.handoff', '进入人工队列', input={'reason': reason},
          output={'conversation_status': 'WAITING_USER', 'agent_id': None})
    mark(handoff=True, handoff_reason=reason, outcome='HANDOFF')
    return "这个问题我需要请人工客服确认一下，已经帮您转过去了，请稍等哦。"


def answer(db: Session, conversation: Conversation, customer: User, text: str,
           on_delta: Callable[[str], None] | None = None) -> Message:
    question_id = db.scalar(select(Message.id).where(Message.conversation_id == conversation.id,
        Message.sender_type == 'CUSTOMER').order_by(Message.id.desc()).limit(1))
    with trace_scope(db, conversation, customer, text, question_message_id=question_id) as recorder:
        event('local.receive', '接收客户问题', input={'content': text, 'user_id': customer.id,
              'conversation_id': conversation.id, 'message_id': question_id}, output={'authenticated': True})
        message = _answer(db, conversation, customer, text, on_delta)
        recorder.finish(status=recorder.values.get('status', 'SUCCESS'),
            outcome=recorder.values.get('outcome', 'ANSWERED'), reply_message_id=message.id, final_reply=message.content)
        if db.get_bind().dialect.name == 'sqlite':
            db.commit()
        return message


def _answer(db: Session, conversation: Conversation, customer: User, text: str,
            on_delta: Callable[[str], None] | None = None) -> Message:
    started = time.monotonic()
    trace_id = active_trace.get().trace_id
    intent = intent_for(text)
    model_row = active_config_row(db, conversation.tenant_id, "model")
    prompt_config = active_prompt_values(db, conversation.tenant_id)
    rag_row = active_config_row(db, conversation.tenant_id, "rag")
    model_config = unpin(model_row.value if model_row else {}, settings())
    rag_config = rag_row.value if rag_row else {}
    selected_model = model_config.get("llm_model") or ("demo-extractive" if ai_config(settings()).llm_mode == "mock" else ai_config(settings()).llm_model)
    execution = SimpleNamespace(intent=intent, status='RUNNING', error=None)
    versions = {'model': model_row.id if model_row else None, 'rag': rag_row.id if rag_row else None}
    mark(model=selected_model, config_versions=versions)
    event('local.configuration', '读取本轮配置快照', input={'tenant_id': conversation.tenant_id},
        output={'versions': versions, 'prompt_keys': sorted(prompt_config),
                'model': model_config, 'prompt': prompt_config, 'rag': rag_config,
                'selected_model': selected_model})
    citations = []
    try:
        decision, route_source, routing_context = route_question(
            db, conversation, customer, text, selected_model, prompt_config)
        intent = execution.intent = decision.intent
        call = lambda name, identifier: business_tool(db, trace_id, conversation.id, customer.id, name, identifier)
        if intent == "human":
            response = handoff(db, conversation, "User requested human")
        elif intent == "chitchat":
            response = _greeting(conversation, text, call)
        elif intent == "clarify":
            mark(outcome='CLARIFY')
            response = decision.question or "您想问哪件商品或哪笔订单呢？发一下商品名称或订单号，我帮您查。"
        elif (decision.route in ("business", "hybrid") and intent in ("product_query", "shipping_query")
              and (presale := _presale_shipping(db, conversation, text, decision, routing_context, call))):
            response = presale
            composition('template', response, [])
        elif intent in ("product_query", "knowledge") and (offer := _bargain(text, decision, routing_context, call)):
            response = offer
            composition('template', response, [])
        elif decision.route in ("business", "hybrid"):
            identifier = decision.order_id
            facts = None
            if intent == "product_query":
                response, facts = product_reply(decision, routing_context, call)
                if (facts and decision.product_field == "info" and not OVERVIEW.search(text)
                        and purchase_query_from(text) is None):
                    # Material, size, use...: the published product notes answer it, with the live
                    # price and stock alongside. Nothing there means a person answers, not a guess.
                    response, citations = _knowledge_answer(
                        db, conversation, execution, text, f"{facts.get('name', '')} {text}".strip(),
                        rag_config, prompt_config, selected_model, None, None, product=facts)
                    composition('llm_knowledge' if not active_trace.get().values.get('handoff') else 'handoff',
                                response, [{'citations': citations}])
                    facts = "answered"
            elif not identifier:
                result = call("list_orders", "")
                orders = result.get("data", {}).get("orders", [])[:5]
                if latest_order_query(text) and orders:
                    # list_orders is scoped to the authenticated customer and account;
                    # adapters return newest orders first. Fetch live facts for that order.
                    identifier = orders[0]["order_id"]
                    event('local.latest_order', '选择客户最新订单', input={'candidate_count': len(orders)},
                          output={'selected_order_id': identifier, 'selection': 'newest_first'})
                elif len(orders) == 1:
                    identifier = orders[0]["order_id"]
                else:
                    listing = "；".join(f"{item['order_id']}：{STATUS_LABELS.get(item.get('status'), item.get('status'))}" for item in orders)
                    response = ("您说的是哪笔订单呢？最近的订单有：" + listing + "，回复订单号就行。"
                                if orders else "暂时没查到您的订单，方便发一下订单号吗？")
                    mark(outcome='CLARIFY')
            if identifier and intent == "business_action":
                action = decision.action
                order = call("get_order", identifier)
                if action == "apply_refund":
                    eligibility = business_tool(db, trace_id, conversation.id, customer.id,
                                                "get_refund_eligibility", identifier)
                    if not eligibility.get("data", {}).get("eligible") or eligibility.get("data", {}).get("refundable_amount") is None:
                        response = handoff(db, conversation, "Refund not eligible or requires review")
                    else:
                        response = _prepare_action(db, conversation, customer, action, identifier, order, eligibility)
                else:
                    response = _prepare_action(db, conversation, customer, action, identifier, order, None)
            elif identifier and intent != "product_query":
                tool = {"order_query": "get_order", "shipping_query": "get_shipping",
                        "refund_query": "get_refund_status", "refund_eligibility": "get_order"}[intent]
                result = call(tool, identifier)
                data = result.get("data", {})
                safe = facts = safe_facts(data)
                if intent == "refund_eligibility":
                    eligibility = call("get_refund_eligibility", identifier).get("data", {})
                    facts = dict(safe, **{k: eligibility[k] for k in ("eligible", "refundable_amount", "requires_human_approval") if k in eligibility})
                if not safe:
                    response = handoff(db, conversation, "Business API returned no displayable facts")
                else:
                    response = (refund_reply(identifier, data) if intent == "refund_query"
                                else f"订单 {identifier}：" + facts_reply(data).rstrip("。"))
                    if intent == "refund_eligibility":
                        response += "。" + ("这笔订单目前可以申请退款，具体以退货规则为准。" if facts.get("eligible") and not facts.get("requires_human_approval") else "这笔订单暂时不能直接申请退款，需要人工客服核实，回复“人工”就能转接。")
            if facts == "answered":
                pass
            elif decision.route == "hybrid" and facts:
                composition('template', response, [{'node_id': active_trace.get().last_business_node, 'business_facts': facts}])
                policy, citations = _knowledge_answer(db, conversation, execution, text, decision.knowledge_query or text,
                    rag_config, prompt_config, selected_model, None, facts)
                response += "\n" + policy
                composition('llm_policy' if not active_trace.get().values.get('handoff') else 'handoff', policy,
                            [{'citations': citations}])
            else:
                composition('template', response, [{'node_id': active_trace.get().last_business_node, 'business_facts': facts}] if facts else [])
        else:
            response, citations = _knowledge_answer(db, conversation, execution, text, text,
                rag_config, prompt_config, selected_model, on_delta)
            composition('llm_knowledge' if not active_trace.get().values.get('handoff') else 'handoff', response,
                        [{'citations': citations}])
        execution.status = "SUCCESS" if conversation.status != "WAITING_USER" else "HANDOFF"
    except ProviderError as exc:
        if exc.code == "ORDER_NOT_FOUND_OR_FORBIDDEN":
            execution.status = "SUCCESS"
            response = "没有查到您名下的这笔订单，麻烦核对一下订单号哦。"
        elif exc.code == "PRODUCT_NOT_FOUND":
            execution.status = "SUCCESS"
            response = "没有找到这件商品，可以发一下商品名称或型号吗？"
        else:
            execution.status = "FAILED"
            execution.error = str(exc)[:500]
            response = handoff(db, conversation, "Provider unavailable")
        citations = []
    execution.latency_ms = int((time.monotonic() - started) * 1000)
    mark(status=execution.status, error=execution.error)
    event('local.reply_check', '确定最终回复', input={'intent': intent, 'conversation_status': conversation.status},
        output={'content': response, 'citations': citations, 'status': execution.status})
    if not active_trace.get().values.get('composition'):
        composition('handoff' if conversation.status == 'WAITING_USER' else 'template', response)
    message = Message(conversation_id=conversation.id, sender_type="AI", content=response, citations=citations)
    db.add(message)
    db.commit()
    db.refresh(message)
    event('local.persist', '保存最终回复', input={'content': response, 'citations': citations},
        output={'reply_message_id': message.id}, location='mysql')
    return message


def _knowledge_answer(db, conversation, execution, text, query, rag_config, prompt_config, selected_model,
                      on_delta=None, facts=None, product=None):
    citations = []
    all_matches = retrieve(db, conversation.tenant_id, query, conversation.account_id)
    matches = all_matches[:rag_config.get("final_top_k", 5)]
    if not matches:
        response = handoff(db, conversation, "Knowledge not found")
    else:
        context = []
        event('local.top_k', '选择最终知识片段', input={'final_top_k': rag_config.get('final_top_k', 5),
            'candidates': [{'chunk_id': chunk.id, 'content': chunk.content, 'source': source, 'score': score}
                           for chunk, source, score in all_matches]},
            output=[{'chunk_id': chunk.id, 'rank': rank, 'used': rank <= len(matches)}
                    for rank, (chunk, source, score) in enumerate(all_matches, 1)])
        for rank, (chunk, source, score) in enumerate(matches, 1):
            version = db.get(DocumentVersion, chunk.document_version_id)
            document = db.get(Document, version.document_id)
            citation = {"document_id": document.id, "version_id": version.id,
                        "title": document.title, "chunk_id": chunk.id}
            citations.append(citation)
            context.append(f"[{rank}] {chunk.content}")
        safety_instruction = prompt_config.get("knowledge_safety_instruction")
        if not safety_instruction:
            citations = []
            return handoff(db, conversation, "Knowledge prompt not configured"), citations
        system = safety_instruction.strip()
        if prompt_config.get("knowledge_instruction"):
            system += "\n" + prompt_config["knowledge_instruction"].strip()
        if facts and prompt_config.get("knowledge_facts_instruction"):
            system += "\n" + prompt_config["knowledge_facts_instruction"].strip()
            context.append("业务系统事实：" + str(facts))
        if product:
            live = {"售价": yuan(product["price"]) if product.get("price") is not None else None,
                    "库存": product.get("inventory"), "状态": STATUS_LABELS.get(str(product.get("status")), product.get("status"))}
            system += "\n" + PRODUCT_ANSWER.format(name=str(product.get("name", ""))[:80],
                                                   facts={k: v for k, v in live.items() if v is not None})
        event('local.prompt', '组装知识回答提示词', input={'question': text, 'knowledge_query': query,
            'citations': citations, 'business_facts': facts, 'history': [],
            'history_used': False, 'knowledge_safety_instruction': safety_instruction,
            'knowledge_instruction': prompt_config.get('knowledge_instruction'),
            'knowledge_facts_instruction': prompt_config.get('knowledge_facts_instruction') if facts else None},
            output={'system': system, 'user': "知识片段：\n" + "\n".join(context) + "\n用户问题：" + text},
            sources=[{'node_id': active_trace.get().node_by_type.get('local.top_k'), 'citations': citations},
                     {'node_id': active_trace.get().last_business_node if facts else None, 'business_facts_included': bool(facts)}])
        response = chat(system, "知识片段：\n" + "\n".join(context) + "\n用户问题：" + text,
                        selected_model, on_delta)
        if not response or "【知识不足】" in response:
            citations = []
            response = handoff(db, conversation, "Knowledge insufficient")
    return response, citations


def _prepare_action(db: Session, conversation: Conversation, customer: User, action: str,
                    order_id: str, order: dict, eligibility: dict | None) -> str:
    detail = order.get("data", {})
    if action == "cancel_order" and detail.get("cancellable") is not True:
        return handoff(db, conversation, "Cancellation not explicitly allowed by business API")
    amount = eligibility.get("data", {}).get("refundable_amount") if eligibility else None
    if detail.get("requires_human_approval") or (eligibility and eligibility.get("data", {}).get("requires_human_approval")):
        return handoff(db, conversation, "Business action requires human approval")
    with step('local.pending_action', '创建待确认业务动作', input={'order_id': order_id, 'action': action,
        'order': order, 'eligibility': eligibility}) as node:
        pending = PendingAction(conversation_id=conversation.id, user_id=customer.id, action=action,
                            order_id=order_id, amount_snapshot=str(amount) if amount is not None else None,
                            idempotency_key=uuid.uuid4().hex,
                            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
                            origin_trace_id=active_trace.get().trace_id, origin_node_id=node.id)
        db.add(pending)
        db.flush()
        node.output({'pending_action_id': pending.id, 'status': pending.status, 'expires_at': pending.expires_at,
                     'amount_snapshot': pending.amount_snapshot})
    mark(outcome='PENDING_CONFIRMATION', pending_action_id=pending.id)
    label = "取消订单" if action == "cancel_order" else "申请退款"
    amount_text = f"，业务系统显示可退金额 {amount}" if amount is not None else ""
    return f"订单 {order_id} 可提交{label}{amount_text}。请点击确认按钮执行；确认编号：{pending.id}。"

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config.settings import settings
from app.core.database import get_db
from app.core.security import role_required
from app.models import User
from app.providers.ai import ProviderError, chat, embed, rerank
from app.services import ai_settings

router = APIRouter(tags=["ai-settings"])
Kind = Literal["llm", "embedding", "rerank"]


class AISettingInput(BaseModel):
    provider: str = Field(min_length=1, max_length=32)
    base_url: str = Field(default="", max_length=300)
    model: str = Field(default="", max_length=120)
    # Empty keeps the saved key; "-" removes it.
    api_key: str = Field(default="", max_length=400)
    dim: int = Field(default=1024, ge=64, le=8192)


@router.get("/api/admin/ai-settings")
def show(_: User = Depends(role_required("ADMIN"))):
    return ai_settings.public(settings())


@router.put("/api/admin/ai-settings/{kind}")
def update(kind: Kind, body: AISettingInput, _: User = Depends(role_required("ADMIN")),
           db: Session = Depends(get_db)):
    if body.provider not in ai_settings.PRESETS[kind]:
        raise HTTPException(422, "不支持的服务商")
    if not body.base_url.strip() or not body.model.strip():
        raise HTTPException(422, "请填写接口地址和模型名称")
    ai_settings.save(db, kind, body.model_dump(), settings())
    return ai_settings.public(settings())


@router.post("/api/admin/ai-settings/{kind}/test")
def test(kind: Kind, _: User = Depends(role_required("ADMIN"))):
    current = ai_settings.effective(kind, settings())
    if not current["base_url"] or not current["model"] or not current["key"]:
        raise HTTPException(422, "请先保存接口地址、模型名称和 API Key")
    try:
        if kind == "llm":
            if current["mode"] == "mock":
                raise HTTPException(422, "当前为演示模式，请先保存完整的对话模型设置")
            chat("只回复：好", "你好")
        elif kind == "embedding":
            embed(["测试"])
        else:
            rerank("保温杯", ["保温杯能保温12小时", "今天天气不错"])
    except ProviderError as exc:
        raise HTTPException(502, f"连接失败（{exc.code}），请检查 Key、模型名称和接口地址") from None
    return {"ok": True, "model": current["model"]}

from datetime import datetime
from sqlalchemy import DateTime, JSON, String
from sqlalchemy.orm import Mapped, mapped_column
from app.models.base import Base, utcnow


class AISetting(Base):
    """Deployment-wide model provider settings (系统 → 大模型设置): one row each for llm, embedding, rerank."""
    __tablename__ = "ai_setting"
    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

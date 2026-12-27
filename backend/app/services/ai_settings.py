"""Model provider settings edited in 系统 → 大模型设置, stored in the ai_setting table.

Saved values override the LLM_*, EMBEDDING_* and RERANK_* variables of backend/.env, which remain
an optional fallback. Keys are never returned to the browser, only their last four characters.
Only the real runtime Settings object is overlaid; tests that patch settings() with their own
namespace keep exactly what they passed.
"""
import time

from sqlalchemy import select

from app.config.settings import Settings

# kind -> provider id -> (name, base url, example model)
PRESETS = {
    "llm": {
        "deepseek": ("DeepSeek", "https://api.deepseek.com", "deepseek-flash"),
        "qwen": ("通义千问（阿里云百炼）", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
        "kimi": ("Kimi（月之暗面）", "https://api.moonshot.cn/v1", "moonshot-v1-8k"),
        "zhipu": ("智谱 GLM", "https://open.bigmodel.cn/api/paas/v4", "glm-4-flash"),
        "doubao": ("豆包（火山方舟）", "https://ark.cn-beijing.volces.com/api/v3", ""),
        "siliconflow": ("硅基流动", "https://api.siliconflow.cn/v1", "deepseek-ai/DeepSeek-V3"),
        "openai": ("OpenAI", "https://api.openai.com/v1", "gpt-4o-mini"),
        "ollama": ("Ollama（本机模型，无需 Key）", "http://127.0.0.1:11434/v1", "qwen2.5:7b"),
        "custom": ("其他 OpenAI 兼容服务", "", ""),
    },
    "embedding": {
        "qwen": ("通义千问（阿里云百炼）", "https://dashscope.aliyuncs.com/compatible-mode/v1", "text-embedding-v4"),
        "siliconflow": ("硅基流动", "https://api.siliconflow.cn/v1", "BAAI/bge-m3"),
        "zhipu": ("智谱 GLM", "https://open.bigmodel.cn/api/paas/v4", "embedding-3"),
        "openai": ("OpenAI", "https://api.openai.com/v1", "text-embedding-3-small"),
        "custom": ("其他 OpenAI 兼容服务", "", ""),
    },
    "rerank": {
        "qwen": ("通义千问（阿里云百炼）", "https://dashscope.aliyuncs.com/compatible-api/v1/reranks", "qwen3.7-text-rerank"),
        "siliconflow": ("硅基流动", "https://api.siliconflow.cn/v1/rerank", "BAAI/bge-reranker-v2-m3"),
        "custom": ("其他兼容服务", "", ""),
    },
}
DEFAULTS = {"llm": "deepseek", "embedding": "qwen", "rerank": "qwen"}
KEYLESS = {"ollama"}
_cache = {"at": 0.0, "value": None}


def _session():
    from app.core.database import SessionLocal
    return SessionLocal()


def load(force: bool = False) -> dict:
    """{kind: saved dict}; cached for a few seconds, empty when the table is missing."""
    if not force and _cache["value"] is not None and time.monotonic() - _cache["at"] < 5:
        return _cache["value"]
    from app.models import AISetting
    try:
        with _session() as db:
            value = {row.name: row.value for row in db.scalars(select(AISetting)).all()}
    except Exception:
        value = {}
    _cache.update(at=time.monotonic(), value=value)
    return value


class _Overlay:
    def __init__(self, base, values):
        self._base, self._values = base, values

    def __getattr__(self, name):
        if name in self._values:
            return self._values[name]
        return getattr(self._base, name)


def ai_config(base):
    """base (settings()) with the saved model settings applied on top."""
    if not isinstance(base, Settings):
        return base
    saved = load()
    if not saved:
        return base
    values = {"ai_base_url": "", "ai_api_key": "",
              "llm_base_url": base.llm_base_url or base.ai_base_url,
              "llm_api_key": base.llm_api_key or base.ai_api_key,
              "embedding_base_url": base.embedding_base_url or base.ai_base_url,
              "embedding_api_key": base.embedding_api_key or base.ai_api_key}
    llm = saved.get("llm")
    if llm:
        key = llm.get("api_key") or (llm.get("provider") if llm.get("provider") in KEYLESS else "")
        values.update(llm_base_url=llm.get("base_url", ""), llm_api_key=key, llm_model=llm.get("model", ""),
                      llm_mode="remote" if key and llm.get("base_url") and llm.get("model") else "mock")
    emb = saved.get("embedding")
    if emb:
        values.update(embedding_base_url=emb.get("base_url", ""), embedding_api_key=emb.get("api_key", ""),
                      embedding_model=emb.get("model", ""), embedding_dim=int(emb.get("dim") or base.embedding_dim))
    rer = saved.get("rerank")
    if rer:
        values.update(rerank_url=rer.get("base_url", ""), rerank_api_key=rer.get("api_key", ""),
                      rerank_model=rer.get("model", ""))
    return _Overlay(base, values)


PINNED = {"llm": ("llm_model",), "embedding": ("embedding_model", "embedding_dim"), "rerank": ("rerank_model",)}


def unpin(model_config: dict, base) -> dict:
    """Drop model names the versioned "model" config pins for kinds saved in 大模型设置, which win."""
    if not isinstance(base, Settings) or not model_config:
        return model_config
    saved = load()
    drop = {field for kind, fields in PINNED.items() if saved.get(kind) for field in fields}
    return {k: v for k, v in model_config.items() if k not in drop}


def effective(kind: str, base) -> dict:
    """What a kind currently uses, saved or from .env, including the key (server side only)."""
    c = ai_config(base)
    if kind == "llm":
        return {"base_url": c.llm_base_url or c.ai_base_url, "model": c.llm_model,
                "key": c.llm_api_key or c.ai_api_key, "mode": c.llm_mode}
    if kind == "embedding":
        return {"base_url": c.embedding_base_url or c.ai_base_url, "model": c.embedding_model,
                "key": c.embedding_api_key or c.ai_api_key, "dim": c.embedding_dim}
    return {"base_url": c.rerank_url, "model": c.rerank_model, "key": c.rerank_api_key}


def public(base) -> dict:
    """Per kind: provider, base_url, model, masked key, whether it is saved, and the presets."""
    saved = load(force=True)
    result = {}
    for kind, presets in PRESETS.items():
        current = effective(kind, base)
        key = current.pop("key", "")
        row = saved.get(kind)
        if row:
            provider = row.get("provider")
        else:
            # Not saved yet: recognise the .env address, else offer the default provider.
            provider = next((p for p, (_, u, _) in presets.items() if u and current["base_url"] == u),
                            "custom" if current["base_url"] else DEFAULTS[kind])
            if not current["base_url"]:
                _, url, model = presets[provider]
                current.update(base_url=url, model=model)
        result[kind] = {
            **current, "provider": provider, "saved": bool(row),
            "key": "" if provider in KEYLESS or not key else "••••" + key[-4:],
            "providers": [{"id": p, "name": n, "base_url": u, "model": m, "keyless": p in KEYLESS}
                          for p, (n, u, m) in presets.items()],
        }
    return result


def save(db, kind: str, data: dict, base) -> None:
    """Empty api_key keeps the current key of the same provider (or the .env one on first save); "-" clears it."""
    from app.models import AISetting
    row = db.get(AISetting, kind)
    previous = (row.value if row else {}) or {}
    key = (data.get("api_key") or "").strip()
    if key == "-":
        key = ""
    elif not key:
        if row and previous.get("provider") == data["provider"]:
            key = previous.get("api_key", "")
        elif not row:
            current = effective(kind, base)
            if current["base_url"].rstrip("/") == data["base_url"].strip().rstrip("/"):
                key = current["key"]
    value = {"provider": data["provider"], "base_url": data["base_url"].strip().rstrip("/"),
             "model": data["model"].strip(), "api_key": key}
    if kind == "embedding":
        value["dim"] = int(data.get("dim") or 1024)
    if row:
        row.value = value
    else:
        db.add(AISetting(name=kind, value=value))
    db.commit()
    _cache["value"] = None

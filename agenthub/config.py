"""AgentHub 全局配置：所有外部依赖与密钥均通过环境变量注入。"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTHUB_", env_file=".env", extra="ignore")

    env: str = "local"
    jwt_secret: str = "agenthub-local-dev-secret-change-in-production-32b"
    jwt_expire_minutes: int = 480
    database_url: str = "sqlite:///./data/agenthub.db"
    redis_url: str = ""
    pgvector_url: str = ""
    otlp_endpoint: str = ""
    langfuse_host: str = ""

    strong_model: str = "deepseek-chat"
    strong_base_url: str = "https://api.deepseek.com/v1"
    strong_api_key: str = ""
    fast_model: str = "qwen-plus"
    fast_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    fast_api_key: str = ""
    model_timeout: float = 20.0
    offline_model: bool = True
    model_enable_reasoning: bool | None = None  # 显式 false 时向推理模型传 enable_reasoning=false

    # 嵌入供应商（5.8 节）：模型/维度/截断策略均为配置数据，切换不改 RAG 代码
    embedding_provider: str = "local-hash"  # local-hash | siliconflow | local-bge-m3 | openai-compatible
    embedding_api_key: str = ""
    embedding_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_model: str = "BAAI/bge-m3"
    embedding_dims: int = 1024
    embedding_max_tokens: int = 8192
    embedding_encoding_format: str = "float"
    embedding_truncation_direction: str = "right"
    embedding_collection: str = "ops-sop"
    embedding_auto_activate: bool = False

    rate_limit_per_min: int = 120
    rag_score_threshold: float = 0.42
    tool_timeout: float = 5.0
    data_max_rows: int = 200

    @property
    def data_dir(self) -> Path:
        p = Path("data")
        p.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache
def get_settings() -> Settings:
    return Settings()

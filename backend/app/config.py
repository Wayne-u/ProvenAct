from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]
TokenBudget = Annotated[int, Field(ge=256)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RAG_", env_file=PROJECT_ROOT / ".env")

    app_name: str = "Local RAG"
    api_prefix: str = "/api"
    data_dir: Path = PROJECT_ROOT / "data"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    chat_model: str = "qwen3.5:4b-rag"
    embedding_model: str = "qwen3-embedding:0.6b-rag"
    embedding_dimensions: int = 1024
    reranker_model: str = "Qwen/Qwen3-Reranker-0.6B"
    reranker_device: str = "cuda"
    reranker_batch_size: int = 2
    reranker_cuda_memory_fraction: float = 0.6
    reranker_gpu_min_commit_gb: float = 10.0
    reranker_idle_timeout_seconds: int = 180
    docling_device: str = "cpu"
    docling_num_threads: int = 2
    docling_layout_batch_size: int = 2
    docling_ocr_batch_size: int = 1
    docling_table_batch_size: int = 1
    evidence_threshold: float = 0.35
    context_chat_evidence_tokens: TokenBudget = 32_000
    context_chat_history_tokens: TokenBudget = 12_000
    context_chat_output_tokens: TokenBudget = 6_000
    context_thinking_output_tokens: TokenBudget = 6_000
    context_agent_evidence_tokens: TokenBudget = 16_000
    context_agent_history_tokens: TokenBudget = 32_000
    context_agent_output_tokens: TokenBudget = 1_600
    context_agent_final_evidence_tokens: TokenBudget = 64_000
    context_agent_final_history_tokens: TokenBudget = 12_000
    context_agent_final_output_tokens: TokenBudget = 8_000
    chat_evidence_budgets: dict[str, int] = {
        "fact": 12_000,
        "standard": 32_000,
        "deep": 64_000,
    }
    chat_history_budgets: dict[str, int] = {
        "fact": 8_000,
        "standard": 16_000,
        "deep": 24_000,
    }
    chat_output_budgets: dict[str, int] = {
        "fact": 3_000,
        "standard": 6_000,
        "deep": 8_000,
        "low": 4_000,
        "medium": 6_000,
        "high": 10_000,
        "xhigh": 16_000,
    }
    chat_recent_turns: int = Field(default=4, ge=1, le=12)
    chat_summary_trigger_tokens: TokenBudget = 16_000
    chat_summary_trigger_messages: int = Field(default=20, ge=4, le=200)
    chat_summary_max_tokens: TokenBudget = 2_000
    chat_tool_max_rounds: int = Field(default=4, ge=1, le=12)
    chat_tool_max_calls: int = Field(default=8, ge=1, le=32)
    chat_tool_result_max_tokens: TokenBudget = 4_000
    chat_tool_total_max_tokens: TokenBudget = 32_000
    research_default_parallel_agents: int = Field(default=3, ge=1, le=3)
    research_default_max_tool_calls: int = Field(default=32, ge=16, le=64)
    research_max_minutes: int = Field(default=20, ge=1, le=60)
    research_max_review_rounds: int = Field(default=1, ge=0, le=3)
    research_branch_evidence_max_tokens: TokenBudget = 16_000
    research_branch_history_max_tokens: TokenBudget = 12_000
    research_decision_output_max_tokens: TokenBudget = 2_000
    research_review_evidence_max_tokens: TokenBudget = 24_000
    research_final_evidence_max_tokens: TokenBudget = 64_000
    research_final_output_max_tokens: TokenBudget = 8_000
    context_safety_ratio: float = Field(default=0.03, ge=0.01, le=0.15)
    context_safety_min_tokens: TokenBudget = 768
    ollama_base_url: str = "http://localhost:11434/v1"
    max_upload_mb: int = 200
    max_import_mb: int = 2048
    session_hours: int = 24
    secure_cookies: bool = False
    allowed_hosts: str = "localhost,127.0.0.1,10.61.64.60,testserver"
    public_https: bool = False
    run_background_worker: bool = True

    @property
    def database_url(self) -> str:
        return f"sqlite:///{(self.data_dir / 'metadata.db').as_posix()}"

    @property
    def lance_dir(self) -> Path:
        return self.data_dir / "lance"

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def artifact_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def log_dir(self) -> Path:
        return PROJECT_ROOT / "logs"

    def ensure_directories(self) -> None:
        for path in (
            self.data_dir,
            self.lance_dir,
            self.upload_dir,
            self.artifact_dir,
            self.log_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    @property
    def trusted_hosts(self) -> list[str]:
        return [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()

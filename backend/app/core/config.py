import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CHAT_MAX_OUTPUT_TOKENS = 32_000
CHAT_TOOL_HARD_LIMIT = 1_024
TokenBudget = Annotated[int, Field(ge=256)]


def _snapshot_root() -> Path:
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"])
    elif os.environ.get("XDG_DATA_HOME"):
        base = Path(os.environ["XDG_DATA_HOME"])
    else:
        base = Path.home() / ".local" / "share"
    return base / "LocalRAG" / "workspace-snapshots"


def _private_state_root() -> Path:
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"])
    elif os.environ.get("XDG_DATA_HOME"):
        base = Path(os.environ["XDG_DATA_HOME"])
    else:
        base = Path.home() / ".local" / "share"
    return base / "LocalRAG" / "private-state"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RAG_", env_file=PROJECT_ROOT / ".env", extra="ignore"
    )

    app_name: str = "Local RAG"
    api_prefix: str = "/api"
    data_dir: Path = PROJECT_ROOT / "data"
    workspace_snapshot_dir: Path = Field(default_factory=_snapshot_root)
    private_state_dir: Path = Field(default_factory=_private_state_root)
    jieba_cache_dir: Path = PROJECT_ROOT / "model_cache" / "jieba"
    chat_model: str = "qwen3.5:4b-rag"
    embedding_model: str = "qwen3-embedding:0.6b-rag"
    embedding_dimensions: int = 1024
    reranker_model: str = "Qwen/Qwen3-Reranker-0.6B"
    reranker_device: str = "cuda"
    reranker_batch_size: int = 2
    reranker_cuda_memory_fraction: float = 0.6
    reranker_gpu_min_commit_gb: float = 10.0
    reranker_idle_timeout_seconds: int = 0
    rag_auto_start: bool = Field(default=False, validation_alias="RAG_AUTO_START")
    local_chat_enabled: bool = False
    local_embedding_enabled: bool = False
    docling_device: str = "cpu"
    docling_num_threads: int = 2
    docling_layout_batch_size: int = 2
    docling_ocr_batch_size: int = 1
    docling_table_batch_size: int = 1
    evidence_threshold: float = 0.35
    chat_evidence_budgets: dict[str, int] = {
        "fact": 12_000,
        "standard": 32_000,
        "deep": 64_000,
    }
    chat_tool_max_rounds: int = Field(
        default=CHAT_TOOL_HARD_LIMIT,
        ge=1,
        le=CHAT_TOOL_HARD_LIMIT,
    )
    chat_tool_max_calls: int = Field(
        default=CHAT_TOOL_HARD_LIMIT,
        ge=1,
        le=CHAT_TOOL_HARD_LIMIT,
    )
    chat_tool_max_calls_per_round: int = Field(default=8, ge=1, le=16)
    chat_run_parallelism: int = Field(default=4, ge=1, le=16)
    chat_tool_parallelism: int = Field(default=4, ge=1, le=8)
    local_inference_parallelism: int = Field(default=1, ge=1, le=8)
    shell_process_parallelism: int = Field(default=4, ge=1, le=16)
    chat_tool_result_max_tokens: TokenBudget = 12_000
    chat_tool_result_batch_max_tokens: TokenBudget = 48_000
    chat_tool_artifact_preview_chars: int = Field(default=2_000, ge=256, le=8_000)
    chat_tool_min_tokens: TokenBudget = 10_000
    context_compaction_trigger_reserve_tokens: TokenBudget = 20_000
    context_compaction_target_ratio: float = Field(default=0.30, ge=0.20, le=0.60)
    context_compaction_target_max_tokens: TokenBudget = 48_000
    context_compaction_recent_raw_tokens: TokenBudget = 16_000
    context_compaction_max_output_tokens: TokenBudget = 12_000
    context_safety_ratio: float = Field(default=0.03, ge=0.01, le=0.15)
    context_safety_min_tokens: TokenBudget = 2_048
    ollama_base_url: str = "http://localhost:11434/v1"
    max_upload_mb: int = 200
    max_import_mb: int = 2048
    web_fetch_connect_timeout_seconds: float = Field(default=10, ge=1, le=60)
    web_fetch_timeout_seconds: float = Field(default=30, ge=5, le=120)
    web_fetch_max_bytes: int = Field(default=25 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    web_fetch_max_redirects: int = Field(default=5, ge=0, le=10)
    session_hours: int = 24
    secure_cookies: bool = False
    allowed_hosts: str = "localhost,127.0.0.1,10.61.64.60,testserver"
    public_https: bool = False
    origin_token: str = ""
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
    def context_artifact_dir(self) -> Path:
        return self.private_state_dir / "context-artifacts"

    @property
    def run_artifact_dir(self) -> Path:
        return self.context_artifact_dir / "runs"

    @property
    def user_skills_dir(self) -> Path:
        return self.private_state_dir / "skills"

    @property
    def log_dir(self) -> Path:
        return PROJECT_ROOT / "logs"

    def ensure_directories(self) -> None:
        for path in (
            self.data_dir,
            self.lance_dir,
            self.upload_dir,
            self.artifact_dir,
            self.workspace_snapshot_dir,
            self.private_state_dir,
            self.context_artifact_dir,
            self.run_artifact_dir,
            self.user_skills_dir,
            self.log_dir,
            self.jieba_cache_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    @property
    def trusted_hosts(self) -> list[str]:
        return [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()

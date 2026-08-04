import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]
AGENT_MAX_OUTPUT_TOKENS = 32_000
AGENT_TOOL_HARD_LIMIT = 1_024
AGENT_TOOL_OUTPUT_PAGE_CHARS = 16_000
AGENT_TOOL_OUTPUT_PAGE_MAX_CHARS = 64_000
TokenBudget = Annotated[int, Field(ge=256)]

DEPRECATED_ENV_RENAMES = {
    "RAG_ALLOWED_HOSTS": "ALLOWED_HOSTS",
    "RAG_APP_NAME": "APP_NAME",
    "RAG_API_PREFIX": "API_PREFIX",
    "RAG_CHAT_EVIDENCE_BUDGETS": "RAG_EVIDENCE_BUDGETS",
    "RAG_CHAT_MODEL": "LOCAL_CHAT_MODEL",
    "RAG_CHAT_RUN_PARALLELISM": "AGENT_RUN_PARALLELISM",
    "RAG_CHAT_TOOL_ARTIFACT_PREVIEW_CHARS": "AGENT_TOOL_ARTIFACT_PREVIEW_CHARS",
    "RAG_CHAT_TOOL_MAX_CALLS": "AGENT_TOOL_MAX_CALLS",
    "RAG_CHAT_TOOL_MAX_CALLS_PER_ROUND": "AGENT_TOOL_MAX_CALLS_PER_ROUND",
    "RAG_CHAT_TOOL_MAX_ROUNDS": "AGENT_TOOL_MAX_ROUNDS",
    "RAG_CHAT_TOOL_MIN_TOKENS": "AGENT_TOOL_MIN_TOKENS",
    "RAG_CHAT_TOOL_PARALLELISM": "AGENT_TOOL_PARALLELISM",
    "RAG_CHAT_TOOL_RESULT_BATCH_MAX_TOKENS": "AGENT_TOOL_RESULT_BATCH_MAX_TOKENS",
    "RAG_CHAT_TOOL_RESULT_MAX_TOKENS": "AGENT_TOOL_RESULT_MAX_TOKENS",
    "RAG_CONTEXT_COMPACTION_MAX_OUTPUT_TOKENS": "AGENT_CONTEXT_COMPACTION_MAX_OUTPUT_TOKENS",
    "RAG_CONTEXT_COMPACTION_RECENT_RAW_TOKENS": "AGENT_CONTEXT_COMPACTION_RECENT_RAW_TOKENS",
    "RAG_CONTEXT_COMPACTION_TARGET_MAX_TOKENS": "AGENT_CONTEXT_COMPACTION_TARGET_MAX_TOKENS",
    "RAG_CONTEXT_COMPACTION_TARGET_RATIO": "AGENT_CONTEXT_COMPACTION_TARGET_RATIO",
    "RAG_CONTEXT_COMPACTION_TRIGGER_RESERVE_TOKENS": "AGENT_CONTEXT_COMPACTION_TRIGGER_RESERVE_TOKENS",
    "RAG_CONTEXT_SAFETY_MIN_TOKENS": "AGENT_CONTEXT_SAFETY_MIN_TOKENS",
    "RAG_CONTEXT_SAFETY_RATIO": "AGENT_CONTEXT_SAFETY_RATIO",
    "RAG_DATA_DIR": "DATA_DIR",
    "RAG_KEYRING_SERVICE_NAME": "KEYRING_SERVICE_NAME",
    "RAG_LOCAL_CHAT_ENABLED": "LOCAL_CHAT_ENABLED",
    "RAG_LOCAL_INFERENCE_PARALLELISM": "LOCAL_INFERENCE_PARALLELISM",
    "RAG_MAX_IMPORT_MB": "IMPORT_MAX_MB",
    "RAG_MAX_UPLOAD_MB": "UPLOAD_MAX_MB",
    "RAG_OLLAMA_BASE_URL": "OLLAMA_BASE_URL",
    "RAG_ORIGIN_TOKEN": "ORIGIN_TOKEN",
    "RAG_PRIVATE_STATE_DIR": "PRIVATE_STATE_DIR",
    "RAG_PUBLIC_HTTPS": "PUBLIC_HTTPS",
    "RAG_RUN_BACKGROUND_WORKER": "BACKGROUND_WORKER_ENABLED",
    "RAG_SECURE_COOKIES": "SECURE_COOKIES",
    "RAG_SESSION_HOURS": "AUTH_SESSION_HOURS",
    "RAG_SHELL_PROCESS_PARALLELISM": "SHELL_PROCESS_PARALLELISM",
    "RAG_WEB_FETCH_CONNECT_TIMEOUT_SECONDS": "WEB_FETCH_CONNECT_TIMEOUT_SECONDS",
    "RAG_WEB_FETCH_MAX_BYTES": "WEB_FETCH_MAX_BYTES",
    "RAG_WEB_FETCH_MAX_REDIRECTS": "WEB_FETCH_MAX_REDIRECTS",
    "RAG_WEB_FETCH_TIMEOUT_SECONDS": "WEB_FETCH_TIMEOUT_SECONDS",
    "RAG_WORKSPACE_SNAPSHOT_DIR": "WORKSPACE_SNAPSHOT_DIR",
}
_ENV_KEY = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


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
        env_file=PROJECT_ROOT / ".env", extra="ignore"
    )

    app_name: str = "ProvenAct"
    api_prefix: str = "/api"
    data_dir: Path = PROJECT_ROOT / "data"
    workspace_snapshot_dir: Path = Field(default_factory=_snapshot_root)
    private_state_dir: Path = Field(default_factory=_private_state_root)
    rag_jieba_cache_dir: Path = PROJECT_ROOT / "model_cache" / "jieba"
    local_chat_model: str = "qwen3.5:4b-rag"
    rag_embedding_model: str = "qwen3-embedding:0.6b-rag"
    rag_embedding_dimensions: int = 1024
    rag_reranker_model: str = "Qwen/Qwen3-Reranker-0.6B"
    rag_reranker_device: str = "cuda"
    rag_reranker_batch_size: int = 2
    rag_reranker_cuda_memory_fraction: float = 0.6
    rag_reranker_gpu_min_commit_gb: float = 10.0
    rag_reranker_idle_timeout_seconds: int = 0
    rag_auto_start: bool = False
    local_chat_enabled: bool = False
    rag_local_embedding_enabled: bool = False
    rag_docling_device: str = "cpu"
    rag_docling_num_threads: int = 2
    rag_docling_layout_batch_size: int = 2
    rag_docling_ocr_batch_size: int = 1
    rag_docling_table_batch_size: int = 1
    rag_evidence_threshold: float = 0.35
    rag_evidence_budgets: dict[str, int] = {
        "fact": 12_000,
        "standard": 32_000,
        "deep": 64_000,
    }
    agent_tool_max_rounds: int = Field(
        default=AGENT_TOOL_HARD_LIMIT,
        ge=1,
        le=AGENT_TOOL_HARD_LIMIT,
    )
    agent_tool_max_calls: int = Field(
        default=AGENT_TOOL_HARD_LIMIT,
        ge=1,
        le=AGENT_TOOL_HARD_LIMIT,
    )
    agent_tool_max_calls_per_round: int = Field(default=8, ge=1, le=16)
    agent_run_parallelism: int = Field(default=4, ge=1, le=16)
    agent_tool_parallelism: int = Field(default=4, ge=1, le=8)
    local_inference_parallelism: int = Field(default=1, ge=1, le=8)
    shell_process_parallelism: int = Field(default=4, ge=1, le=16)
    shell_detached_parallelism: int = Field(default=3, ge=1, le=15)
    shell_foreground_yield_seconds: int = Field(default=25, ge=1, le=300)
    agent_tool_result_max_tokens: TokenBudget = 12_000
    agent_tool_result_batch_max_tokens: TokenBudget = 48_000
    agent_tool_artifact_preview_chars: int = Field(default=8_000, ge=256, le=8_000)
    agent_tool_output_page_chars: int = Field(
        default=AGENT_TOOL_OUTPUT_PAGE_CHARS,
        ge=1_000,
        le=AGENT_TOOL_OUTPUT_PAGE_MAX_CHARS,
    )
    agent_tool_min_tokens: TokenBudget = 10_000
    agent_context_compaction_trigger_reserve_tokens: TokenBudget = 20_000
    agent_context_compaction_target_ratio: float = Field(default=0.30, ge=0.20, le=0.60)
    agent_context_compaction_target_max_tokens: TokenBudget = 48_000
    agent_context_compaction_recent_raw_tokens: TokenBudget = 16_000
    agent_context_compaction_max_output_tokens: TokenBudget = 12_000
    agent_context_safety_ratio: float = Field(default=0.03, ge=0.01, le=0.15)
    agent_context_safety_min_tokens: TokenBudget = 2_048
    ollama_base_url: str = "http://localhost:11434/v1"
    upload_max_mb: int = 200
    import_max_mb: int = 2048
    web_fetch_connect_timeout_seconds: float = Field(default=10, ge=1, le=60)
    web_fetch_timeout_seconds: float = Field(default=30, ge=5, le=120)
    web_fetch_max_bytes: int = Field(default=25 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    web_fetch_max_redirects: int = Field(default=5, ge=0, le=10)
    auth_session_hours: int = 24
    secure_cookies: bool = False
    allowed_hosts: str = "localhost,127.0.0.1,10.61.64.60,testserver"
    public_https: bool = False
    origin_token: str = ""
    background_worker_enabled: bool = True

    @model_validator(mode="after")
    def reserve_foreground_shell_process(self) -> "Settings":
        if self.shell_detached_parallelism >= self.shell_process_parallelism:
            raise ValueError(
                "SHELL_DETACHED_PARALLELISM 必须小于 SHELL_PROCESS_PARALLELISM"
            )
        return self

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
    def chat_attachment_dir(self) -> Path:
        return self.upload_dir / "chat-attachments"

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
            self.chat_attachment_dir,
            self.artifact_dir,
            self.workspace_snapshot_dir,
            self.private_state_dir,
            self.context_artifact_dir,
            self.run_artifact_dir,
            self.user_skills_dir,
            self.log_dir,
            self.rag_jieba_cache_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    @property
    def trusted_hosts(self) -> list[str]:
        return [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]


@lru_cache
def get_settings() -> Settings:
    _reject_deprecated_environment()
    return Settings()


def _reject_deprecated_environment() -> None:
    configured = set(os.environ)
    env_file = PROJECT_ROOT / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            match = _ENV_KEY.match(line)
            if match:
                configured.add(match.group(1))
    obsolete = sorted(configured & DEPRECATED_ENV_RENAMES.keys())
    if obsolete:
        replacements = ", ".join(
            f"{name} -> {DEPRECATED_ENV_RENAMES[name]}" for name in obsolete
        )
        raise RuntimeError(f"Deprecated environment variable names: {replacements}")

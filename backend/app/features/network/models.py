from __future__ import annotations

from sqlalchemy import Boolean, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ...persistence.database import Base
from ...persistence.models import TimestampMixin


class NetworkProviderConfig(Base, TimestampMixin):
    __tablename__ = "network_provider_configs"

    provider: Mapped[str] = mapped_column(String(24), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    credential_ref: Mapped[str | None] = mapped_column(String(200))


class ProjectNetworkSettings(Base, TimestampMixin):
    __tablename__ = "project_network_settings"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    search_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    fetch_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    search_provider: Mapped[str] = mapped_column(String(24), default="tavily")
    search_mode: Mapped[str] = mapped_column(String(16), default="balanced")
    safe_search: Mapped[str] = mapped_column(String(16), default="moderate")
    blocked_domains_json: Mapped[str] = mapped_column(Text, default="[]")

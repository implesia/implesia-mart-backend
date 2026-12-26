from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

_JSON = JSON().with_variant(JSONB(), "postgresql")


class CmsRevision(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Draft & published revision snapshots for Admin Website CMS targets.

    target_key examples:
      - "site_header"
      - "site_footer"
      - "home_layout"
      - "page:<page_id>"
    """

    __tablename__ = "cms_revisions"
    __table_args__ = (
        Index("ix_cms_revisions_target_status_ver", "target_key", "status", "version_number"),
    )

    target_key: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    payload: Mapped[dict[str, Any]] = mapped_column(
        _JSON, nullable=False, default=dict, server_default="{}"
    )
    note: Mapped[str] = mapped_column(String(240), nullable=False, default="", server_default="")
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )


class CmsCustomPage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Dynamic Admin CMS pages with custom slugs, SEO meta, sections, and draft/publish state."""

    __tablename__ = "cms_custom_pages"

    slug: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    title_bn: Mapped[str] = mapped_column(
        String(160), nullable=False, default="", server_default=""
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default="draft"
    )
    seo_title: Mapped[str] = mapped_column(
        String(160), nullable=False, default="", server_default=""
    )
    seo_description: Mapped[str] = mapped_column(
        String(320), nullable=False, default="", server_default=""
    )
    og_image_url: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default=""
    )
    sections: Mapped[list[dict[str, Any]]] = mapped_column(
        _JSON, nullable=False, default=list, server_default="[]"
    )
    draft_payload: Mapped[dict[str, Any] | None] = mapped_column(_JSON, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HomeLayoutConfig(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Ordered homepage section layout, visibility, custom blocks, and per-section styling."""

    __tablename__ = "home_layout_config"

    slug: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)
    published_sections: Mapped[list[dict[str, Any]]] = mapped_column(
        _JSON, nullable=False, default=list, server_default="[]"
    )
    draft_sections: Mapped[list[dict[str, Any]] | None] = mapped_column(_JSON, nullable=True)

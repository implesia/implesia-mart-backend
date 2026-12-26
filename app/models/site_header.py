from typing import Any

from sqlalchemy import JSON, Boolean, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

_JSON = JSON().with_variant(JSONB(), "postgresql")


class SiteHeader(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """The storefront top navigation. One row; with no row the built-in menu is served.

    The links are one ordered JSON list (label, href, enabled) because an editor replaces the
    whole menu as a unit. They are validated on write and re-validated on read.
    """

    __tablename__ = "site_header"

    slug: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)
    items: Mapped[list[dict[str, Any]]] = mapped_column(
        _JSON, nullable=False, default=list, server_default="[]"
    )
    # Optional navbar logo: an uploaded `/media/header/..` path (or http(s) link). Empty means the
    # built-in logo is shown.
    logo_src: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default=""
    )
    logo_alt: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )
    announcement_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    announcement_text: Mapped[str] = mapped_column(
        String(240), nullable=False, default="", server_default=""
    )
    announcement_text_bn: Mapped[str] = mapped_column(
        String(240), nullable=False, default="", server_default=""
    )
    announcement_href: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default=""
    )
    announcement_bg: Mapped[str] = mapped_column(
        String(24), nullable=False, default="#0b5e56", server_default="#0b5e56"
    )
    announcement_text_color: Mapped[str] = mapped_column(
        String(24), nullable=False, default="#ffffff", server_default="#ffffff"
    )

    def __repr__(self) -> str:
        return f"<SiteHeader {self.slug}>"

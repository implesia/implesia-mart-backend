import re

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.blogs.posts import cover_ref_ok
from app.schemas.common import WriteModel
from app.schemas.site_footer import FooterLink, clean, no_html

MAX_ITEMS = 10
_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


class HeaderWrite(WriteModel):
    """The whole menu, in display order, plus optional navbar logo & announcement bar. Link rules
    are the footer's (site path, http(s), mailto: or tel:; no javascript:, data: or
    protocol-relative targets)."""

    items: list[FooterLink] = Field(min_length=1, max_length=MAX_ITEMS)
    logo_src: str = Field("", max_length=255)
    logo_alt: str = Field("", max_length=120)
    announcement_enabled: bool = False
    announcement_text: str = Field("", max_length=240)
    announcement_text_bn: str = Field("", max_length=240)
    announcement_href: str = Field("", max_length=255)
    announcement_bg: str = Field("#0b5e56", max_length=24)
    announcement_text_color: str = Field("#ffffff", max_length=24)

    _clean = field_validator(
        "logo_src",
        "logo_alt",
        "announcement_text",
        "announcement_text_bn",
        "announcement_href",
        "announcement_bg",
        "announcement_text_color",
        mode="before",
    )(clean)
    _plain = field_validator("logo_alt", "announcement_text", "announcement_text_bn")(no_html)

    @field_validator("logo_src")
    @classmethod
    def _logo(cls, value: str) -> str:
        if not cover_ref_ok(value):
            raise ValueError("Use a site path starting with / or an http(s) link")
        return value

    @field_validator("announcement_href")
    @classmethod
    def _ann_href(cls, value: str) -> str:
        v = value.strip()
        if not v:
            return ""
        low = v.lower()
        if low.startswith(("javascript:", "data:", "vbscript:", "//")):
            raise ValueError("Use a safe site path starting with / or an http(s) link")
        if not (v.startswith("/") or low.startswith(("http://", "https://", "mailto:", "tel:"))):
            raise ValueError("Announcement link must start with /, http(s)://, mailto: or tel:")
        return v

    @field_validator("announcement_bg")
    @classmethod
    def _ann_bg(cls, value: str) -> str:
        v = value.strip() or "#0b5e56"
        if not _HEX_RE.match(v):
            raise ValueError("Announcement background must be a 6-digit hex color")
        return v.lower()

    @field_validator("announcement_text_color")
    @classmethod
    def _ann_fg(cls, value: str) -> str:
        v = value.strip() or "#ffffff"
        if not _HEX_RE.match(v):
            raise ValueError("Announcement text color must be a 6-digit hex color")
        return v.lower()

    @model_validator(mode="after")
    def _something_shown(self) -> "HeaderWrite":
        if not any(item.enabled for item in self.items):
            raise ValueError("Keep at least one menu link shown")
        if self.logo_src and not self.logo_alt:
            raise ValueError("Describe the logo for screen readers")
        return self


class HeaderPublic(BaseModel):
    """What the storefront renders: only enabled links, logo, and optional announcement bar."""

    items: list[FooterLink]
    logo_src: str = ""
    logo_alt: str = ""
    announcement_enabled: bool = False
    announcement_text: str = ""
    announcement_text_bn: str = ""
    announcement_href: str = ""
    announcement_bg: str = "#0b5e56"
    announcement_text_color: str = "#ffffff"


class HeaderAdmin(HeaderPublic):
    """Every link an editor can change, including hidden ones."""

    is_default: bool = False
    logo_needs_upload: bool = False

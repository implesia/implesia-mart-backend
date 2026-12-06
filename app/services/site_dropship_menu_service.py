"""Idempotent, append-only, undoable helpers for adding the Dropshipping link to CMS menus."""

from __future__ import annotations

from urllib.parse import urlparse

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import UnprocessableError
from app.models.user import User
from app.schemas.common import WriteModel
from app.schemas.site_footer import FooterAdmin, FooterLink, FooterSection, FooterWrite
from app.schemas.site_header import MAX_ITEMS, HeaderAdmin, HeaderWrite
from app.services import (
    audit_service,
    dropshipping_service,
    public_cache,
    site_footer_service,
    site_header_service,
)

DROPSHIPPING_HREF = "/dropshipping"
DEFAULT_DROPSHIPPING_LABEL = "Dropshipping"


class AddDropshippingLinkRequest(WriteModel):
    label: str = Field(default=DEFAULT_DROPSHIPPING_LABEL, min_length=1, max_length=80)


class UndoDropshippingLinkRequest(WriteModel):
    restore_default: bool = False


class DropshippingMenuStatus(BaseModel):
    header_has_link: bool
    header_enabled: bool
    header_label: str | None = None
    header_is_default: bool
    footer_has_link: bool
    footer_enabled: bool
    footer_label: str | None = None
    footer_section_title: str | None = None
    footer_is_default: bool
    show_home_dual_strip: bool


class HeaderDropshippingLinkResult(BaseModel):
    added: bool
    already_present: bool
    was_default: bool
    header: HeaderAdmin


class FooterDropshippingLinkResult(BaseModel):
    added: bool
    already_present: bool
    was_default: bool
    section_title: str | None = None
    footer: FooterAdmin


def is_dropshipping_href(href: str | None) -> bool:
    """Return True if href points to /dropshipping regardless of trailing slash, query, or host."""
    if not href or not href.strip():
        return False
    parsed = urlparse(href.strip())
    path = (parsed.path or "").rstrip("/").lower()
    return path == DROPSHIPPING_HREF


def _find_header_dropshipping_link(header: HeaderAdmin) -> FooterLink | None:
    for item in header.items:
        if is_dropshipping_href(item.href):
            return item
    return None


def _find_footer_dropshipping_link(
    footer: FooterAdmin,
) -> tuple[FooterLink | None, str | None]:
    for section in footer.sections:
        for link in section.links:
            if is_dropshipping_href(link.href):
                return link, section.title
    for link in footer.legal_links:
        if is_dropshipping_href(link.href):
            return link, "Legal"
    return None, None


async def get_menu_status(db: AsyncSession) -> DropshippingMenuStatus:
    header = await site_header_service.admin_view(db)
    footer = await site_footer_service.admin_view(db)
    ds_settings = await dropshipping_service.get_settings_row(db)

    h_link = _find_header_dropshipping_link(header)
    f_link, f_section = _find_footer_dropshipping_link(footer)
    return DropshippingMenuStatus(
        header_has_link=h_link is not None,
        header_enabled=bool(h_link.enabled) if h_link else False,
        header_label=h_link.label if h_link else None,
        header_is_default=header.is_default,
        footer_has_link=f_link is not None,
        footer_enabled=bool(f_link.enabled) if f_link else False,
        footer_label=f_link.label if f_link else None,
        footer_section_title=f_section,
        footer_is_default=footer.is_default,
        show_home_dual_strip=bool(ds_settings.show_home_dual_strip),
    )


async def add_to_header(
    db: AsyncSession,
    *,
    actor: User,
    label: str = DEFAULT_DROPSHIPPING_LABEL,
) -> HeaderDropshippingLinkResult:
    """Idempotently append a Dropshipping link to the CMS header (desktop + mobile menu)."""
    current = await site_header_service.admin_view(db)
    existing = _find_header_dropshipping_link(current)
    if existing is not None:
        return HeaderDropshippingLinkResult(
            added=False,
            already_present=True,
            was_default=current.is_default,
            header=current,
        )

    if len(current.items) >= MAX_ITEMS:
        raise UnprocessableError(
            f"Header menu already has the maximum of {MAX_ITEMS} links. "
            "Remove an unused link before adding Dropshipping.",
            code="header_menu_full",
        )

    clean_label = (label or DEFAULT_DROPSHIPPING_LABEL).strip() or DEFAULT_DROPSHIPPING_LABEL
    new_items = [
        *current.items,
        FooterLink(label=clean_label, href=DROPSHIPPING_HREF, enabled=True),
    ]
    updated = await site_header_service.update(
        db,
        HeaderWrite(
            items=new_items,
            logo_src=current.logo_src,
            logo_alt=current.logo_alt,
        ),
    )
    await audit_service.record(
        db,
        actor_id=actor.id,
        action="site_header.dropshipping_link_added",
        target_type="site_header",
        target_id="main",
        metadata={
            "label": clean_label,
            "href": DROPSHIPPING_HREF,
            "was_default": current.is_default,
            "item_count": len(updated.items),
        },
    )
    await db.commit()
    await public_cache.invalidate_site_header()
    return HeaderDropshippingLinkResult(
        added=True,
        already_present=False,
        was_default=current.is_default,
        header=updated,
    )


async def undo_header(
    db: AsyncSession,
    *,
    actor: User,
    restore_default: bool = False,
) -> HeaderAdmin:
    """Undo the one-click Dropshipping link addition in the CMS header."""
    if restore_default:
        restored = await site_header_service.reset(db)
        await audit_service.record(
            db,
            actor_id=actor.id,
            action="site_header.dropshipping_link_undone",
            target_type="site_header",
            target_id="main",
            metadata={"restore_default": True},
        )
        await db.commit()
        await public_cache.invalidate_site_header()
        return restored

    current = await site_header_service.admin_view(db)
    remaining = [item for item in current.items if not is_dropshipping_href(item.href)]
    if len(remaining) == len(current.items):
        return current
    if not any(item.enabled for item in remaining):
        raise UnprocessableError(
            "Cannot remove the Dropshipping link because it is the only visible header link.",
            code="header_last_visible_link",
        )
    updated = await site_header_service.update(
        db,
        HeaderWrite(
            items=remaining,
            logo_src=current.logo_src,
            logo_alt=current.logo_alt,
        ),
    )
    await audit_service.record(
        db,
        actor_id=actor.id,
        action="site_header.dropshipping_link_undone",
        target_type="site_header",
        target_id="main",
        metadata={"restore_default": False, "item_count": len(updated.items)},
    )
    await db.commit()
    await public_cache.invalidate_site_header()
    return updated


async def add_to_footer(
    db: AsyncSession,
    *,
    actor: User,
    label: str = DEFAULT_DROPSHIPPING_LABEL,
) -> FooterDropshippingLinkResult:
    """Idempotently append a Dropshipping link to the CMS footer without altering existing items."""
    current = await site_footer_service.admin_view(db)
    existing, existing_section = _find_footer_dropshipping_link(current)
    if existing is not None:
        return FooterDropshippingLinkResult(
            added=False,
            already_present=True,
            was_default=current.is_default,
            section_title=existing_section,
            footer=current,
        )

    clean_label = (label or DEFAULT_DROPSHIPPING_LABEL).strip() or DEFAULT_DROPSHIPPING_LABEL
    new_link = FooterLink(label=clean_label, href=DROPSHIPPING_HREF, enabled=True)
    sections = [
        section.model_copy(update={"links": list(section.links)}) for section in current.sections
    ]

    target_section_title: str
    target_idx: int | None = None
    for idx, section in enumerate(sections):
        if section.enabled and len(section.links) < 12:
            target_idx = idx
            break
    if target_idx is None:
        for idx, section in enumerate(sections):
            if len(section.links) < 12:
                target_idx = idx
                break

    if target_idx is not None:
        sections[target_idx].links.append(new_link)
        target_section_title = sections[target_idx].title
    elif len(sections) < 8:
        sections.append(
            FooterSection(title=DEFAULT_DROPSHIPPING_LABEL, enabled=True, links=[new_link])
        )
        target_section_title = DEFAULT_DROPSHIPPING_LABEL
    else:
        raise UnprocessableError(
            "All footer sections are full. Remove an unused link before adding Dropshipping.",
            code="footer_menu_full",
        )

    updated = await site_footer_service.update(
        db,
        FooterWrite(
            brand_name=current.brand_name,
            description=current.description,
            logo_src=current.logo_src,
            logo_alt=current.logo_alt,
            address=current.address,
            copyright_text=current.copyright_text,
            show_contact=current.show_contact,
            show_social=current.show_social,
            show_whatsapp_cta=current.show_whatsapp_cta,
            sections=sections,
            trust_points=current.trust_points,
            legal_links=current.legal_links,
        ),
    )
    await audit_service.record(
        db,
        actor_id=actor.id,
        action="site_footer.dropshipping_link_added",
        target_type="site_footer",
        target_id="main",
        metadata={
            "label": clean_label,
            "href": DROPSHIPPING_HREF,
            "section_title": target_section_title,
            "was_default": current.is_default,
        },
    )
    await db.commit()
    await public_cache.invalidate_site_footer()
    return FooterDropshippingLinkResult(
        added=True,
        already_present=False,
        was_default=current.is_default,
        section_title=target_section_title,
        footer=updated,
    )


async def undo_footer(
    db: AsyncSession,
    *,
    actor: User,
    restore_default: bool = False,
) -> FooterAdmin:
    """Undo the one-click Dropshipping link addition in the CMS footer."""
    if restore_default:
        restored = await site_footer_service.reset(db)
        await audit_service.record(
            db,
            actor_id=actor.id,
            action="site_footer.dropshipping_link_undone",
            target_type="site_footer",
            target_id="main",
            metadata={"restore_default": True},
        )
        await db.commit()
        await public_cache.invalidate_site_footer()
        return restored

    current = await site_footer_service.admin_view(db)
    changed = False
    new_sections: list[FooterSection] = []
    for section in current.sections:
        filtered = [link for link in section.links if not is_dropshipping_href(link.href)]
        if len(filtered) != len(section.links):
            changed = True
            if not filtered and section.title.strip().lower() == "dropshipping":
                continue
        new_sections.append(section.model_copy(update={"links": filtered}))

    if not changed:
        return current

    updated = await site_footer_service.update(
        db,
        FooterWrite(
            brand_name=current.brand_name,
            description=current.description,
            logo_src=current.logo_src,
            logo_alt=current.logo_alt,
            address=current.address,
            copyright_text=current.copyright_text,
            show_contact=current.show_contact,
            show_social=current.show_social,
            show_whatsapp_cta=current.show_whatsapp_cta,
            sections=new_sections,
            trust_points=current.trust_points,
            legal_links=current.legal_links,
        ),
    )
    await audit_service.record(
        db,
        actor_id=actor.id,
        action="site_footer.dropshipping_link_undone",
        target_type="site_footer",
        target_id="main",
        metadata={"restore_default": False},
    )
    await db.commit()
    await public_cache.invalidate_site_footer()
    return updated

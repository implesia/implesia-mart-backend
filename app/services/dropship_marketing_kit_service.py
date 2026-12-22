"""Phase 4 (F2): Partner Marketing Kit per product — streaming zip, Bangla captions & tracking."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import re
import socket
import tempfile
import uuid
import zipfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urlencode, urljoin, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import NotFoundError, PermissionDeniedError
from app.models.dropshipper_store import DropshipperStore, DropshipperStoreProduct
from app.models.dropshipping import (
    DropshipperMarketingEvent,
    DropshipperProfile,
    DropshipperStatus,
)
from app.models.order import Order, OrderItem
from app.models.product import Product
from app.models.user import User
from app.services import dropship_subscription_service
from app.services.redis_client import redis_client

MAX_ZIP_BYTES = 25 * 1024 * 1024  # 25 MB streaming cap per zip
MAX_SINGLE_FILE_BYTES = 18 * 1024 * 1024  # oversized videos offered individually
ALLOWED_CHANNELS = frozenset(
    {"facebook", "whatsapp", "messenger", "copy_link", "web_share", "zip_download", "direct"}
)
_BOT_UA_RE = re.compile(
    r"(bot|crawl|spider|slurp|facebookexternalhit|whatsapp|telegrambot|curl|wget|python-requests|"
    r"headlesschrome|lighthouse|pingdom|uptime)",
    re.IGNORECASE,
)
_MAX_MEDIA_REDIRECTS = 3
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
_CLOUD_METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("169.254.170.2"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class MarketingKitMediaItem(BaseModel):
    kind: str  # "image" | "video"
    url: str
    filename: str
    alt: str = ""
    oversized: bool = False


class MarketingCaptionTemplate(BaseModel):
    style: str  # "short" | "detailed" | "offer"
    label_bn: str
    label_en: str
    text: str


class MarketingProductStats(BaseModel):
    shares: int = 0
    visits: int = 0
    attributed_orders: int = 0


class MarketingKitDetailRead(BaseModel):
    product_id: uuid.UUID
    product_slug: str
    product_title: str
    selling_price: int
    price_warning: str | None = None
    store_published: bool
    store_disabled_reason: str | None = None
    store_slug: str | None = None
    store_product_url: str | None = None
    highlights: list[str] = Field(default_factory=list)
    delivery_line_bn: str
    captions: list[MarketingCaptionTemplate] = Field(default_factory=list)
    media: list[MarketingKitMediaItem] = Field(default_factory=list)
    oversized_media: list[MarketingKitMediaItem] = Field(default_factory=list)
    marketing_footer: str = ""
    ai_generation_enabled: bool = False  # Clean hook for future AI caption generation (disabled)
    stats: MarketingProductStats = Field(default_factory=MarketingProductStats)


class MarketingShareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: str = Field(default="copy_link", max_length=32)


class MarketingFooterUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    marketing_footer: str = Field(default="", max_length=300)


class PublicMarketingVisitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_slug: str = Field(min_length=1, max_length=160)
    channel: str = Field(default="direct", max_length=32)
    session_key: str = Field(default="", max_length=120)


class MostSharedProductItem(BaseModel):
    product_id: uuid.UUID
    product_title: str
    product_slug: str
    image_src: str
    shares: int
    visits: int
    attributed_orders: int


class PartnerMarketingStatsRead(BaseModel):
    total_shares: int
    total_visits: int
    total_attributed_orders: int
    most_shared: list[MostSharedProductItem] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Pure Helpers (Store Base URL, UTM Builder, Bangla Caption Templates, AI Hook)
# ---------------------------------------------------------------------------


def build_store_base_url(
    store_slug: str,
    *,
    origin: str | None = None,
    custom_domain: str | None = None,
) -> str:
    """Single source of truth for partner store base URL (ready for custom domains later)."""
    if custom_domain and custom_domain.strip():
        dom = custom_domain.strip().rstrip("/")
        if not dom.startswith(("http://", "https://")):
            dom = f"https://{dom}"
        return dom
    base = (origin or settings.admin_base_url or "https://implesiamart.com").strip().rstrip("/")
    return f"{base}/s/{store_slug.strip()}"


def build_store_product_utm_url(
    store_slug: str,
    product_slug: str,
    *,
    channel: str = "facebook",
    origin: str | None = None,
    custom_domain: str | None = None,
) -> str:
    base = build_store_base_url(store_slug, origin=origin, custom_domain=custom_domain)
    ch = channel.strip().lower() if channel.strip().lower() in ALLOWED_CHANNELS else "direct"
    qs = urlencode(
        {
            "utm_source": ch,
            "utm_medium": "share",
            "utm_campaign": "kit",
            "utm_content": ch,
        }
    )
    return f"{base}/products/{product_slug.strip()}?{qs}"


def extract_product_highlights(product: Product) -> list[str]:
    """Extract 3-5 clean bullet highlights from existing product content (never cost/supplier)."""
    highlights: list[str] = []
    content = product.content if isinstance(product.content, dict) else {}

    for key in ("highlights", "features", "bullet_points", "key_features"):
        val = content.get(key)
        if isinstance(val, list):
            for item in val:
                text = str(item).strip()
                if text and text not in highlights:
                    highlights.append(text[:120])
                if len(highlights) >= 5:
                    return highlights

    specs = content.get("specifications") or content.get("specs")
    if isinstance(specs, list):
        for row in specs:
            if isinstance(row, dict):
                label = str(row.get("label") or row.get("name") or "").strip()
                val = str(row.get("value") or "").strip()
                if label and val:
                    line = f"{label}: {val}"[:120]
                    if line not in highlights:
                        highlights.append(line)
            if len(highlights) >= 5:
                return highlights

    if product.subtitle and product.subtitle.strip():
        highlights.append(product.subtitle.strip()[:120])

    if not highlights:
        highlights.append("১০০% আসল ও যাচাইকৃত কোয়ালিটি")
        highlights.append("সারা বাংলাদেশে হোম ডেলিভারি সুবিধা")
        highlights.append("পণ্য হাতে পেয়ে টাকা পরিশোধ (ক্যাশ অন ডেলিভারি)")

    return highlights[:5]


def generate_bangla_captions(
    *,
    title: str,
    price: int,
    highlights: list[str],
    delivery_line_bn: str,
    store_url: str | None,
    shop_name: str,
    shop_phone: str,
    footer: str,
) -> list[MarketingCaptionTemplate]:
    """Template-based Bangla caption generator (zero external AI calls)."""
    price_str = f"৳{price:,}"
    bullet_block = "\n".join(f"✅ {h}" for h in highlights[:5])
    link_line = f"🛒 অর্ডার করুন: {store_url}" if store_url else "📩 অর্ডার করতে ইনবক্স করুন বা কল করুন"
    footer_clean = footer.strip()
    if not footer_clean:
        parts = [shop_name.strip()]
        if shop_phone.strip():
            parts.append(f"হেল্পলাইন: {shop_phone.strip()}")
        footer_clean = " | ".join(p for p in parts if p)
    hashtags = "#OnlineShoppingBD #CashOnDelivery #Bangladesh #GadgetBD"

    short_text = (
        f"✨ {title}\n"
        f"💰 দাম মাত্র: {price_str}\n"
        f"🚚 {delivery_line_bn}\n\n"
        f"{link_line}\n"
        f"{footer_clean}\n"
        f"{hashtags}"
    )

    detailed_text = (
        f"🔥 {title} — এখন স্টকে!\n\n"
        f"{bullet_block}\n\n"
        f"💰 মূল্য: {price_str}\n"
        f"🚚 {delivery_line_bn}\n\n"
        f"{link_line}\n"
        f"{footer_clean}\n"
        f"{hashtags}"
    )

    offer_text = (
        f"⚡ স্পেশাল অফার! {title}\n"
        f"💥 আজকের দাম মাত্র {price_str}!\n\n"
        f"{bullet_block}\n\n"
        f"🚚 {delivery_line_bn} (কোনো অগ্রিম ছাড়াই অর্ডার করতে পারেন)\n"
        f"{link_line}\n"
        f"{footer_clean}\n"
        f"{hashtags}"
    )

    return [
        MarketingCaptionTemplate(
            style="short",
            label_bn="সংক্ষিপ্ত পোস্ট",
            label_en="Short",
            text=short_text,
        ),
        MarketingCaptionTemplate(
            style="detailed",
            label_bn="বিস্তারিত বিবরণ",
            label_en="Detailed",
            text=detailed_text,
        ),
        MarketingCaptionTemplate(
            style="offer",
            label_bn="অফার স্টাইল",
            label_en="Offer Style",
            text=offer_text,
        ),
    ]


async def generate_ai_caption_hook(
    *,
    title: str,
    price: int,
    highlights: list[str],
) -> str | None:
    """Disabled interface hook for future AI caption generation (makes zero external calls)."""
    _ = (title, price, highlights)
    return None


def _safe_filename(slug: str, index: int, src: str, fallback_ext: str) -> str:
    clean_slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", slug).strip("-")[:48] or "product"
    ext = Path(src.split("?")[0]).suffix.lower()
    if ext not in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".webm"}:
        ext = fallback_ext
    return f"{index:02d}-{clean_slug}{ext}"


def _extract_product_media(product: Product) -> list[MarketingKitMediaItem]:
    """Collect original product images & videos with clean filenames (no internal UUIDs)."""
    seen: set[str] = set()
    items: list[MarketingKitMediaItem] = []

    def _add(kind: str, raw_src: str, alt: str = "") -> None:
        src = (raw_src or "").strip()
        if not src or src in seen:
            return
        seen.add(src)
        idx = len(items) + 1
        ext = ".mp4" if kind == "video" else ".jpg"
        items.append(
            MarketingKitMediaItem(
                kind=kind,
                url=src,
                filename=_safe_filename(product.slug, idx, src, ext),
                alt=alt,
            )
        )

    if product.image_src:
        _add("image", product.image_src, product.title)

    content = product.content if isinstance(product.content, dict) else {}
    gallery = content.get("gallery")
    if isinstance(gallery, list):
        for entry in gallery:
            if not isinstance(entry, dict):
                continue
            kind = str(entry.get("kind") or "image").lower()
            if kind == "youtube":
                continue
            src = str(entry.get("src") or entry.get("url") or "").strip()
            alt = str(entry.get("alt") or product.title).strip()
            _add("video" if kind == "video" else "image", src, alt)

    return items


# ---------------------------------------------------------------------------
# Service Methods
# ---------------------------------------------------------------------------


async def _ensure_marketing_kit_allowed(
    db: AsyncSession, user: User
) -> tuple[DropshipperProfile, DropshipperStore | None]:
    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    if profile is None:
        raise NotFoundError("Dropshipper profile not found")

    try:
        eff = await dropship_subscription_service.resolve_effective_plan(db, user.id)
        if not bool(getattr(eff.plan, "allow_marketing_kit", True)):
            raise PermissionDeniedError(
                "Marketing kit is not enabled on your current plan.",
                code="plan_feature_locked",
            )
    except PermissionDeniedError:
        raise
    except Exception:  # noqa: BLE001
        pass

    store = await db.scalar(
        select(DropshipperStore).where(DropshipperStore.dropshipper_id == user.id)
    )
    return profile, store


async def _load_partner_product(
    db: AsyncSession,
    user: User,
    product_id: uuid.UUID,
    store: DropshipperStore | None,
) -> tuple[Product, DropshipperStoreProduct | None]:
    product = await db.get(Product, product_id)
    if product is None or not product.published:
        raise NotFoundError("Product not found")

    store_prod: DropshipperStoreProduct | None = None
    if store is not None:
        store_prod = await db.scalar(
            select(DropshipperStoreProduct).where(
                DropshipperStoreProduct.store_id == store.id,
                DropshipperStoreProduct.product_id == product.id,
            )
        )

    if not product.allow_dropshipping and store_prod is None:
        raise PermissionDeniedError("This product is not available in the dropshipping catalog.")
    return product, store_prod


def _resolve_selling_price(
    product: Product, store_prod: DropshipperStoreProduct | None
) -> tuple[int, str | None]:
    fallback = int(product.price or 0)
    min_sell = int(product.min_sell_price or 0)
    if store_prod is None or int(store_prod.selling_price or 0) <= 0:
        return (
            max(fallback, min_sell),
            "আপনার স্টোরে এই পণ্যের বিক্রয়মূল্য সেট করা নেই — ডিফল্ট প্রস্তাবিত মূল্য দেখানো হচ্ছে।",
        )
    sp = int(store_prod.selling_price)
    if min_sell > 0 and sp < min_sell:
        return (
            max(fallback, min_sell),
            f"আপনার সেট করা মূল্য (৳{sp}) সর্বনিম্ন সীমার (৳{min_sell}) নিচে — ডিফল্ট মূল্য দেখানো হচ্ছে।",
        )
    return sp, None


async def _product_stats(
    db: AsyncSession, dropshipper_id: uuid.UUID, product_id: uuid.UUID
) -> MarketingProductStats:
    shares = int(
        await db.scalar(
            select(func.count(DropshipperMarketingEvent.id)).where(
                DropshipperMarketingEvent.dropshipper_id == dropshipper_id,
                DropshipperMarketingEvent.product_id == product_id,
                DropshipperMarketingEvent.event_type == "share",
            )
        )
        or 0
    )
    visits = int(
        await db.scalar(
            select(func.count(DropshipperMarketingEvent.id)).where(
                DropshipperMarketingEvent.dropshipper_id == dropshipper_id,
                DropshipperMarketingEvent.product_id == product_id,
                DropshipperMarketingEvent.event_type == "visit",
            )
        )
        or 0
    )
    attributed_orders = int(
        await db.scalar(
            select(func.count(func.distinct(Order.id)))
            .join(OrderItem, OrderItem.order_id == Order.id)
            .where(
                Order.dropshipper_id == dropshipper_id,
                Order.utm_campaign == "kit",
                OrderItem.product_id == product_id,
            )
        )
        or 0
    )
    return MarketingProductStats(
        shares=shares,
        visits=visits,
        attributed_orders=attributed_orders,
    )


async def get_marketing_kit_detail(
    db: AsyncSession,
    user: User,
    product_id: uuid.UUID,
) -> MarketingKitDetailRead:
    profile, store = await _ensure_marketing_kit_allowed(db, user)
    product, store_prod = await _load_partner_product(db, user, product_id, store)

    selling_price, price_warning = _resolve_selling_price(product, store_prod)
    highlights = extract_product_highlights(product)
    delivery_line_bn = "সারা বাংলাদেশে ক্যাশ অন ডেলিভারি (ঢাকায় ১–২ দিন, ঢাকার বাইরে ২–৪ দিন)"

    store_published = False
    store_disabled_reason: str | None = None
    store_slug: str | None = store.slug if store is not None else profile.shop_slug
    store_product_url: str | None = None

    if profile.status != DropshipperStatus.APPROVED.value:
        store_disabled_reason = "আপনার পার্টনার অ্যাকাউন্ট সক্রিয় নয় — স্টোর লিংক এখন বন্ধ আছে।"
    elif store is None or not store.is_published or not store.slug:
        store_disabled_reason = (
            "আপনার স্টোর এখনো পাবলিশ করা হয়নি — স্টোরফ্রন্ট স্টুডিও থেকে পাবলিশ করলে সরাসরি লিংক চালু হবে।"
        )
    else:
        store_published = True
        store_product_url = build_store_product_utm_url(
            store.slug, product.slug, channel="facebook"
        )

    captions = generate_bangla_captions(
        title=product.title,
        price=selling_price,
        highlights=highlights,
        delivery_line_bn=delivery_line_bn,
        store_url=store_product_url,
        shop_name=profile.shop_name,
        shop_phone=profile.shop_phone,
        footer=profile.marketing_footer,
    )

    all_media = _extract_product_media(product)
    stats = await _product_stats(db, user.id, product.id)

    return MarketingKitDetailRead(
        product_id=product.id,
        product_slug=product.slug,
        product_title=product.title,
        selling_price=selling_price,
        price_warning=price_warning,
        store_published=store_published,
        store_disabled_reason=store_disabled_reason,
        store_slug=store_slug,
        store_product_url=store_product_url,
        highlights=highlights,
        delivery_line_bn=delivery_line_bn,
        captions=captions,
        media=all_media,
        oversized_media=[],
        marketing_footer=profile.marketing_footer,
        ai_generation_enabled=False,
        stats=stats,
    )


def _safe_media_relative_path(rel: str) -> str | None:
    """Return a contained media-root relative path, or None when the path is unsafe."""
    text = rel.strip()
    for _ in range(3):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    if (
        not text
        or text.startswith(("/", "\\"))
        or "\\" in text
        or ".." in text
        or "://" in text
        or "\x00" in text
    ):
        return None
    return text.lstrip("/")


def _read_local_media_sync(rel: str, max_bytes: int) -> bytes | None:
    safe_rel = _safe_media_relative_path(rel)
    if safe_rel is None:
        return None
    root_resolved = Path(settings.media_root).resolve()
    local_path = (root_resolved / safe_rel).resolve()
    if not local_path.is_relative_to(root_resolved) or not local_path.is_file():
        return None
    if local_path.stat().st_size > max_bytes:
        return None
    return local_path.read_bytes()


def _configured_public_media_hosts() -> frozenset[str]:
    hosts: set[str] = set()
    for raw in (settings.media_public_base_url, settings.s3_endpoint_url):
        host = urlsplit(raw.strip()).hostname
        if host:
            hosts.add(host.rstrip(".").lower())
    return frozenset(hosts)


def _normalize_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _ip_is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip in _CLOUD_METADATA_IPS:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK:
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
    )


def _resolve_host_ips_sync(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return []
    ips: list[str] = []
    seen: set[str] = set()
    for info in infos:
        addr = str(info[4][0])
        if addr not in seen:
            seen.add(addr)
            ips.append(addr)
    return ips


async def _remote_media_url_allowed(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return False
    if parts.username or parts.password:
        return False
    host = parts.hostname.rstrip(".").lower()
    if host not in _configured_public_media_hosts():
        return False
    literal = _normalize_ip(host)
    resolved = (
        [host]
        if literal is not None
        else await asyncio.to_thread(_resolve_host_ips_sync, host)
    )
    if not resolved:
        return False
    for raw_ip in resolved:
        ip = _normalize_ip(raw_ip)
        if ip is None or _ip_is_blocked(ip):
            return False
    return True


def _media_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=15.0, follow_redirects=False)


async def _read_remote_media_bytes(url: str, max_bytes: int) -> bytes | None:
    current = url
    try:
        async with _media_http_client() as client:
            for _ in range(_MAX_MEDIA_REDIRECTS + 1):
                if not await _remote_media_url_allowed(current):
                    return None
                async with client.stream("GET", current) as resp:
                    if resp.status_code in _REDIRECT_STATUSES:
                        location = resp.headers.get("location")
                        if not location:
                            return None
                        current = urljoin(current, location)
                        continue
                    if resp.status_code != 200:
                        return None
                    cl = resp.headers.get("content-length")
                    if cl and cl.isdigit() and int(cl) > max_bytes:
                        return None
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            return None
                    return bytes(buf)
    except Exception:  # noqa: BLE001
        return None
    return None


async def _read_media_bytes_bounded(src: str, max_bytes: int) -> bytes | None:
    """Read local MEDIA_ROOT file or fetch an allowlisted public media URL within max_bytes."""
    cleaned = src.strip()
    if cleaned.startswith("/media/"):
        rel = cleaned.removeprefix("/media/")
        safe_rel = _safe_media_relative_path(rel)
        if safe_rel is None:
            return None
        local_data = await asyncio.to_thread(_read_local_media_sync, safe_rel, max_bytes)
        if local_data is not None:
            return local_data
        public_base = settings.media_public_base_url.strip().rstrip("/")
        if public_base:
            cleaned = f"{public_base}/{safe_rel}"
        else:
            return None

    if not cleaned.startswith(("http://", "https://")):
        return None
    return await _read_remote_media_bytes(cleaned, max_bytes)


async def build_marketing_kit_zip_stream(
    db: AsyncSession,
    user: User,
    product_id: uuid.UUID,
) -> tuple[str, AsyncIterator[bytes]]:
    """Build a disk-spooled zip (never holds large zip in RAM) of product media + UTF-8 caption."""
    kit = await get_marketing_kit_detail(db, user, product_id)

    # Record zip_download share event
    db.add(
        DropshipperMarketingEvent(
            dropshipper_id=user.id,
            product_id=product_id,
            event_type="share",
            channel="zip_download",
        )
    )
    await db.commit()

    # Closed in _aiter()'s finally block after StreamingResponse finishes.
    spooled = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024)  # noqa: SIM115
    total_written = 0
    skipped_large: list[str] = []

    with zipfile.ZipFile(spooled, mode="w", compression=zipfile.ZIP_STORED) as zf:
        caption_parts = [f"=== {c.label_bn} ({c.label_en}) ===\n{c.text}" for c in kit.captions]
        caption_body = "\n\n".join(caption_parts)
        # UTF-8 with BOM so Bangla renders cleanly in Windows Notepad & mobile viewers
        caption_bytes = ("\ufeff" + caption_body).encode("utf-8")
        zf.writestr("caption.txt", caption_bytes)
        total_written += len(caption_bytes)

        for item in kit.media:
            remaining = MAX_ZIP_BYTES - total_written
            if remaining <= 0:
                skipped_large.append(f"{item.filename}: {item.url}")
                continue
            limit = min(MAX_SINGLE_FILE_BYTES, remaining)
            data = await _read_media_bytes_bounded(item.url, limit)
            if data is None:
                skipped_large.append(f"{item.filename}: {item.url}")
                continue
            zf.writestr(item.filename, data)
            total_written += len(data)

        if skipped_large:
            notice = (
                "Large media files were omitted from this zip to keep downloads fast. "
                "Download them individually from the Marketing Kit panel:\n"
                + "\n".join(skipped_large)
            )
            zf.writestr("large-files-links.txt", ("\ufeff" + notice).encode("utf-8"))

    spooled.seek(0)
    clean_slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", kit.product_slug).strip("-")[:48] or "product"
    filename = f"{clean_slug}-marketing-kit.zip"

    async def _aiter() -> AsyncIterator[bytes]:
        try:
            while True:
                chunk = spooled.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            spooled.close()

    return filename, _aiter()


async def record_share_event(
    db: AsyncSession,
    user: User,
    product_id: uuid.UUID,
    channel: str,
) -> MarketingProductStats:
    _profile, store = await _ensure_marketing_kit_allowed(db, user)
    await _load_partner_product(db, user, product_id, store)
    ch = channel.strip().lower() if channel.strip().lower() in ALLOWED_CHANNELS else "copy_link"
    db.add(
        DropshipperMarketingEvent(
            dropshipper_id=user.id,
            product_id=product_id,
            event_type="share",
            channel=ch,
        )
    )
    await db.commit()
    return await _product_stats(db, user.id, product_id)


async def update_marketing_footer(
    db: AsyncSession,
    user: User,
    footer: str,
) -> str:
    profile, _store = await _ensure_marketing_kit_allowed(db, user)
    clean = footer.strip()[:300]
    profile.marketing_footer = clean
    await db.commit()
    return clean


async def record_public_visit_event(
    db: AsyncSession,
    *,
    store_slug: str,
    product_slug: str,
    channel: str,
    session_key: str,
    user_agent: str,
) -> bool:
    """Record a kit-UTM storefront visit; filters bots, dedupes per session, stores ZERO IP/PII."""
    if user_agent and _BOT_UA_RE.search(user_agent):
        return False

    store = await db.scalar(
        select(DropshipperStore).where(
            DropshipperStore.slug == store_slug.strip().lower(),
            DropshipperStore.is_published.is_(True),
        )
    )
    if store is None:
        return False

    product = await db.scalar(
        select(Product).where(
            Product.slug == product_slug.strip(),
            Product.published.is_(True),
        )
    )
    if product is None:
        return False

    ch = channel.strip().lower() if channel.strip().lower() in ALLOWED_CHANNELS else "direct"
    sess_hash = (
        hashlib.sha256(f"{store.id}:{product.id}:{session_key.strip()}".encode()).hexdigest()[:32]
        if session_key.strip()
        else None
    )

    if sess_hash is not None:
        cache_key = f"mkt_visit:{sess_hash}"
        try:
            if await redis_client.get_str(cache_key) is not None:
                return False
            await redis_client.set_str(cache_key, "1", ttl_seconds=1800)
        except Exception:  # noqa: BLE001
            # Fallback DB dedupe within 30 minutes
            cutoff = datetime.now(UTC) - timedelta(minutes=30)
            dup = await db.scalar(
                select(DropshipperMarketingEvent.id).where(
                    DropshipperMarketingEvent.dropshipper_id == store.dropshipper_id,
                    DropshipperMarketingEvent.product_id == product.id,
                    DropshipperMarketingEvent.event_type == "visit",
                    DropshipperMarketingEvent.session_hash == sess_hash,
                    DropshipperMarketingEvent.created_at >= cutoff,
                )
            )
            if dup is not None:
                return False

    db.add(
        DropshipperMarketingEvent(
            dropshipper_id=store.dropshipper_id,
            product_id=product.id,
            event_type="visit",
            channel=ch,
            session_hash=sess_hash,
        )
    )
    await db.commit()
    return True


async def get_partner_marketing_stats(
    db: AsyncSession,
    user: User,
    *,
    limit: int = 5,
) -> PartnerMarketingStatsRead:
    await _ensure_marketing_kit_allowed(db, user)

    total_shares = int(
        await db.scalar(
            select(func.count(DropshipperMarketingEvent.id)).where(
                DropshipperMarketingEvent.dropshipper_id == user.id,
                DropshipperMarketingEvent.event_type == "share",
            )
        )
        or 0
    )
    total_visits = int(
        await db.scalar(
            select(func.count(DropshipperMarketingEvent.id)).where(
                DropshipperMarketingEvent.dropshipper_id == user.id,
                DropshipperMarketingEvent.event_type == "visit",
            )
        )
        or 0
    )
    total_orders = int(
        await db.scalar(
            select(func.count(Order.id)).where(
                Order.dropshipper_id == user.id,
                Order.utm_campaign == "kit",
            )
        )
        or 0
    )

    top_rows = (
        await db.execute(
            select(
                DropshipperMarketingEvent.product_id,
                func.count(DropshipperMarketingEvent.id).label("cnt"),
            )
            .where(
                DropshipperMarketingEvent.dropshipper_id == user.id,
                DropshipperMarketingEvent.event_type == "share",
            )
            .group_by(DropshipperMarketingEvent.product_id)
            .order_by(func.count(DropshipperMarketingEvent.id).desc())
            .limit(max(1, min(limit, 20)))
        )
    ).all()

    most_shared: list[MostSharedProductItem] = []
    for prod_id, _cnt in top_rows:
        prod = await db.get(Product, prod_id)
        if prod is None:
            continue
        st = await _product_stats(db, user.id, prod.id)
        most_shared.append(
            MostSharedProductItem(
                product_id=prod.id,
                product_title=prod.title,
                product_slug=prod.slug,
                image_src=prod.image_src or "",
                shares=st.shares,
                visits=st.visits,
                attributed_orders=st.attributed_orders,
            )
        )

    return PartnerMarketingStatsRead(
        total_shares=total_shares,
        total_visits=total_visits,
        total_attributed_orders=total_orders,
        most_shared=most_shared,
    )

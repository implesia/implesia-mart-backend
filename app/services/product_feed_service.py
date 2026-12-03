"""Phase 6B product feed generator for Meta Commerce Manager & Google Merchant Center."""

from __future__ import annotations

import re
from xml.etree import ElementTree as ET

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.product import Product
from app.services.redis_client import redis_client

FEED_CACHE_KEY = "pub:products:feed:xml"
FEED_CACHE_TTL_SECONDS = 60
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def clean_feed_text(text: str | None, *, max_len: int) -> str:
    """Strip HTML tags, collapse whitespace, and trim to max_len for feed compliance."""
    if not text:
        return ""
    plain = _HTML_TAG_RE.sub(" ", text)
    plain = _WS_RE.sub(" ", plain).strip()
    if len(plain) > max_len:
        plain = plain[: max_len - 1].rstrip() + "…"
    return plain


def resolve_feed_image_url(image_src: str | None, media_base_url: str) -> str:
    if not image_src:
        return ""
    src = image_src.strip()
    if src.startswith("http://") or src.startswith("https://"):
        return src
    base = media_base_url.rstrip("/")
    if not src.startswith("/"):
        src = f"/{src}"
    return f"{base}{src}"


async def generate_product_feed_xml(
    db: AsyncSession,
    *,
    site_url: str,
    media_base_url: str,
    use_cache: bool = True,
) -> str:
    """Build RSS 2.0 + Google Shopping namespace XML feed for published, in-stock products."""
    if use_cache:
        cached = await redis_client.get_str(FEED_CACHE_KEY)
        if cached is not None:
            return cached

    products = list(
        (
            await db.scalars(
                select(Product)
                .where(
                    Product.published.is_(True),
                    Product.status == "available",
                    Product.price > 0,
                    or_(Product.quantity.is_(None), Product.quantity > 0),
                )
                .order_by(Product.sort_order.asc(), Product.created_at.desc())
                .limit(5000)
            )
        ).all()
    )

    clean_site = site_url.rstrip("/")
    ET.register_namespace("g", "http://base.google.com/ns/1.0")
    rss = ET.Element("rss", attrib={"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "Implesia Mart Product Feed"
    ET.SubElement(channel, "link").text = clean_site
    ET.SubElement(channel, "description").text = (
        "Published in-stock electronics and gadgets from Implesia Mart Bangladesh"
    )

    g_ns = "{http://base.google.com/ns/1.0}"
    for p in products:
        title = clean_feed_text(p.title, max_len=150)
        if not title:
            continue
        desc = (
            clean_feed_text(p.seo_description or p.subtitle, max_len=5000)
            or f"{title} — Original product with nationwide Cash on Delivery from Implesia Mart."
        )
        image_link = resolve_feed_image_url(p.image_src, media_base_url)
        if not image_link:
            continue

        item = ET.SubElement(channel, "item")
        ET.SubElement(item, f"{g_ns}id").text = str(p.id)
        ET.SubElement(item, f"{g_ns}title").text = title
        ET.SubElement(item, f"{g_ns}description").text = desc
        ET.SubElement(item, f"{g_ns}link").text = f"{clean_site}/products/{p.slug}"
        ET.SubElement(item, f"{g_ns}image_link").text = image_link
        ET.SubElement(item, f"{g_ns}availability").text = "in_stock"
        ET.SubElement(item, f"{g_ns}price").text = f"{int(p.price)}.00 BDT"
        ET.SubElement(item, f"{g_ns}condition").text = "new"
        ET.SubElement(item, f"{g_ns}brand").text = "Implesia Mart"
        if p.compare_at_price is not None and p.compare_at_price > p.price:
            ET.SubElement(item, f"{g_ns}sale_price").text = f"{int(p.price)}.00 BDT"
            # Swap base price to compare_at_price per Google Merchant / Meta spec
            price_el = item.find(f"{g_ns}price")
            if price_el is not None:
                price_el.text = f"{int(p.compare_at_price)}.00 BDT"

    xml_str = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(
        rss, encoding="unicode"
    )
    if use_cache:
        await redis_client.set_str(FEED_CACHE_KEY, xml_str, ttl_seconds=FEED_CACHE_TTL_SECONDS)
    return xml_str

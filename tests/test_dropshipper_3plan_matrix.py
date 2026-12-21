"""Regression tests for the finalized 3-plan Dropshipper matrix (Starter / Growth / Business)."""

import pytest

from app.core.exceptions import PlanLimitError
from app.models.storefront_engine import StoreTemplate, StoreTemplateTier
from app.services.dropship_subscription_service import _DEFAULT_PLANS, _default_starter_plan_read
from app.services.storefront_engine_service import (
    StorefrontEntitlements,
    assert_can_use_template,
    can_use_template,
)


def _sample_templates() -> list[StoreTemplate]:
    return [
        StoreTemplate(
            key="modern_tech",
            name_bn="মডার্ন টেক",
            name_en="Modern Tech",
            tier=StoreTemplateTier.FREE.value,
            is_multi_page=False,
            is_active=True,
            sort_order=0,
        ),
        StoreTemplate(
            key="minimal_boutique",
            name_bn="মিনিমাল বুটিক",
            name_en="Minimal Boutique",
            tier=StoreTemplateTier.FREE.value,
            is_multi_page=False,
            is_active=True,
            sort_order=1,
        ),
        StoreTemplate(
            key="flash_deal",
            name_bn="ফ্ল্যাশ ডিল",
            name_en="Flash Deal",
            tier=StoreTemplateTier.FREE.value,
            is_multi_page=False,
            is_active=True,
            sort_order=2,
        ),
        StoreTemplate(
            key="mega_store",
            name_bn="মেগা স্টোর",
            name_en="Mega Store",
            tier=StoreTemplateTier.BUSINESS.value,
            is_multi_page=True,
            is_active=True,
            sort_order=3,
        ),
        StoreTemplate(
            key="brand_showcase",
            name_bn="ব্র্যান্ড শোকেস",
            name_en="Brand Showcase",
            tier=StoreTemplateTier.BUSINESS.value,
            is_multi_page=True,
            is_active=True,
            sort_order=4,
        ),
    ]


def test_default_plans_match_finalized_3plan_matrix() -> None:
    by_slug = {p["slug"]: p for p in _DEFAULT_PLANS}

    starter = by_slug["starter"]
    assert starter["max_templates"] == 1
    assert starter["max_external_products"] == 0
    assert starter["allow_landing_funnel"] is False
    assert starter["max_landing_pages"] == 0
    assert starter["allow_incomplete_recovery"] is False
    assert starter["allow_capi_and_gtm"] is False
    assert starter["allow_ad_profit_analytics"] is False
    assert starter["allow_custom_domain"] is False
    assert starter["hide_powered_by"] is False
    assert starter["allow_multi_page_templates"] is False

    growth = by_slug["growth"]
    assert growth["max_templates"] == 3
    assert growth["max_external_products"] == 15
    assert growth["allow_landing_funnel"] is True
    assert growth["max_landing_pages"] == 5
    assert growth["allow_incomplete_recovery"] is True
    assert growth["allow_capi_and_gtm"] is True
    assert growth["allow_ad_profit_analytics"] is True
    assert growth["allow_custom_domain"] is False
    assert growth["hide_powered_by"] is False
    assert growth["allow_multi_page_templates"] is False

    business = by_slug["business"]
    assert business["max_templates"] is None
    assert business["max_external_products"] is None
    assert business["allow_landing_funnel"] is True
    assert business["max_landing_pages"] is None
    assert business["allow_incomplete_recovery"] is True
    assert business["allow_capi_and_gtm"] is True
    assert business["allow_ad_profit_analytics"] is True
    assert business["allow_custom_domain"] is True
    assert business["hide_powered_by"] is True
    assert business["allow_multi_page_templates"] is True


def test_fallback_starter_plan_read_has_zero_external_products() -> None:
    fallback = _default_starter_plan_read()
    assert fallback.max_external_products == 0
    assert fallback.max_templates == 1
    assert fallback.max_landing_pages == 0
    assert fallback.allow_landing_funnel is False
    assert fallback.allow_capi_and_gtm is False
    assert fallback.hide_powered_by is False


def test_template_gating_starter_1_growth_3_business_5() -> None:
    templates = _sample_templates()

    starter_ent = StorefrontEntitlements(
        plan_slug="starter",
        is_launch_free_mode=False,
        max_custom_pages=0,
        allow_multi_page_templates=False,
        max_sections_per_page=12,
        max_published_versions=10,
        max_templates=1,
    )
    starter_unlocked = [t.key for t in templates if can_use_template(starter_ent, t)]
    assert starter_unlocked == ["modern_tech"]

    with pytest.raises(PlanLimitError) as exc_growth:
        assert_can_use_template(starter_ent, templates[1])
    assert exc_growth.value.required_plan == "growth"

    with pytest.raises(PlanLimitError) as exc_biz:
        assert_can_use_template(starter_ent, templates[3])
    assert exc_biz.value.required_plan == "business"

    growth_ent = StorefrontEntitlements(
        plan_slug="growth",
        is_launch_free_mode=False,
        max_custom_pages=0,
        allow_multi_page_templates=False,
        max_sections_per_page=12,
        max_published_versions=10,
        max_templates=3,
    )
    growth_unlocked = [t.key for t in templates if can_use_template(growth_ent, t)]
    assert growth_unlocked == ["modern_tech", "minimal_boutique", "flash_deal"]

    business_ent = StorefrontEntitlements(
        plan_slug="business",
        is_launch_free_mode=False,
        max_custom_pages=10,
        allow_multi_page_templates=True,
        max_sections_per_page=12,
        max_published_versions=10,
        max_templates=None,
    )
    business_unlocked = [t.key for t in templates if can_use_template(business_ent, t)]
    assert len(business_unlocked) == 5

"""Pure Asia/Dhaka fixed payout schedule calculator & account masking helpers (Phase 2 / F5)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.models.dropshipping import DropshipperPayoutRequest, DropshippingSettings

DHAKA_TZ = ZoneInfo("Asia/Dhaka")

WEEKDAY_NAME_TO_INT: dict[str, int] = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}

INT_TO_WEEKDAY_SHORT: dict[int, str] = {
    0: "mon",
    1: "tue",
    2: "wed",
    3: "thu",
    4: "fri",
    5: "sat",
    6: "sun",
}


@dataclass(frozen=True)
class PayoutScheduleInfo:
    next_payout_date: str  # YYYY-MM-DD in Asia/Dhaka
    cutoff_at: datetime  # UTC-aware cutoff timestamp for next_payout_date
    weekdays: list[str]
    holidays: list[str]
    cutoff_hour_dhaka: int


def mask_payout_account(account_number: str | None) -> str:
    """Mask payout account/mobile number for logs, notifications, and audit metadata."""
    raw = (account_number or "").strip()
    if not raw:
        return "***"
    if len(raw) <= 4:
        return "*" * len(raw)
    if len(raw) <= 7:
        return f"{raw[:2]}***{raw[-2:]}"
    return f"{raw[:3]}****{raw[-4:]}"


def parse_payout_weekdays(raw: str | None) -> list[int]:
    """Parse comma-separated weekday names (e.g. 'mon,thu') into sorted Python weekday ints."""
    if not raw:
        return [0, 3]
    found: set[int] = set()
    for token in raw.split(","):
        cleaned = token.strip().lower()
        if cleaned in WEEKDAY_NAME_TO_INT:
            found.add(WEEKDAY_NAME_TO_INT[cleaned])
    return sorted(found) if found else [0, 3]


def normalize_payout_weekdays(raw: str | None) -> str:
    return ",".join(INT_TO_WEEKDAY_SHORT[d] for d in parse_payout_weekdays(raw))


def parse_payout_holidays(raw: str | None) -> set[date]:
    """Parse comma-separated YYYY-MM-DD holiday dates (Asia/Dhaka)."""
    out: set[date] = set()
    if not raw:
        return out
    for token in raw.split(","):
        cleaned = token.strip()
        if not cleaned:
            continue
        try:
            out.add(date.fromisoformat(cleaned))
        except ValueError:
            continue
    return out


def cutoff_for_payout_date(scheduled_date: str, cutoff_hour_dhaka: int) -> datetime:
    """Return the UTC-aware cutoff datetime for a given YYYY-MM-DD Asia/Dhaka payout date."""
    hour = max(0, min(23, int(cutoff_hour_dhaka)))
    day = date.fromisoformat(scheduled_date)
    dt_dhaka = datetime.combine(day, time(hour=hour, minute=0, second=0), tzinfo=DHAKA_TZ)
    return dt_dhaka.astimezone(UTC)


def compute_next_payout_schedule(
    settings: DropshippingSettings,
    *,
    now: datetime | None = None,
) -> PayoutScheduleInfo:
    """Compute the next fixed payout date and cutoff timestamp in Asia/Dhaka, skipping holidays."""
    current_utc = now or datetime.now(UTC)
    if current_utc.tzinfo is None:
        current_utc = current_utc.replace(tzinfo=UTC)
    current_dhaka = current_utc.astimezone(DHAKA_TZ)

    weekdays = parse_payout_weekdays(getattr(settings, "payout_weekdays", None))
    holidays = parse_payout_holidays(getattr(settings, "payout_holidays", None))
    cutoff_hour = max(0, min(23, int(getattr(settings, "payout_cutoff_hour_dhaka", 14) or 14)))

    chosen: date | None = None
    for offset in range(0, 62):
        candidate = current_dhaka.date() + timedelta(days=offset)
        if candidate.weekday() not in weekdays:
            continue
        if candidate in holidays:
            continue
        cutoff_dt_dhaka = datetime.combine(
            candidate,
            time(hour=cutoff_hour, minute=0, second=0),
            tzinfo=DHAKA_TZ,
        )
        if offset == 0 and current_dhaka >= cutoff_dt_dhaka:
            continue
        chosen = candidate
        break

    if chosen is None:
        chosen = current_dhaka.date() + timedelta(days=1)

    chosen_str = chosen.isoformat()
    return PayoutScheduleInfo(
        next_payout_date=chosen_str,
        cutoff_at=cutoff_for_payout_date(chosen_str, cutoff_hour),
        weekdays=[INT_TO_WEEKDAY_SHORT[d] for d in weekdays],
        holidays=sorted(d.isoformat() for d in holidays),
        cutoff_hour_dhaka=cutoff_hour,
    )


def can_partner_cancel_payout(
    payout: DropshipperPayoutRequest,
    settings: DropshippingSettings,
    *,
    now: datetime | None = None,
) -> bool:
    """Partners may cancel a pending payout request strictly before its scheduled cutoff."""
    if payout.status != "pending":
        return False
    current_utc = now or datetime.now(UTC)
    if current_utc.tzinfo is None:
        current_utc = current_utc.replace(tzinfo=UTC)
    if not payout.scheduled_payout_date:
        return True
    try:
        cutoff_hour = max(0, min(23, int(getattr(settings, "payout_cutoff_hour_dhaka", 14) or 14)))
        cutoff = cutoff_for_payout_date(payout.scheduled_payout_date, cutoff_hour)
    except ValueError:
        return True
    return current_utc < cutoff

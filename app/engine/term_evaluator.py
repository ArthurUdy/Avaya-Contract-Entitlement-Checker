"""Deterministic date, Grace Period (calendar months), and Service Hours evaluation."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.parsers.html_utils import parse_report_date


def add_calendar_months(base_date: date, months: int) -> date:
    """Add exact calendar months, clamping day to the target month's last day."""
    total_months = (base_date.year * 12 + (base_date.month - 1)) + months
    year = total_months // 12
    month = (total_months % 12) + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(base_date.day, last_day))


@dataclass(frozen=True)
class TermEvaluation:
    state: str                   # active | grace_period | pending_soon | expired | cancelled | unknown
    start_date: date | None
    end_date: date | None
    days_expired: int | None = None
    grace_until: date | None = None
    grace_days_remaining: int | None = None


def evaluate_term(
    status: str,
    start_date_str: str,
    end_date_str: str,
    *,
    cancel_date_str: str = "",
    reference_date: date | None = None,
    grace_months: int = 2,
    pending_window_days: int = 30,
) -> TermEvaluation:
    """Evaluate contract or asset entitlement lifecycle against reference_date."""
    ref = reference_date or date.today()
    st = (status or "").strip().lower()
    start_dt = parse_report_date(start_date_str)
    end_dt = parse_report_date(end_date_str)
    cancel_dt = parse_report_date(cancel_date_str)

    if st in ("cancelled", "canceled"):
        return TermEvaluation(state="cancelled", start_date=start_dt, end_date=end_dt)
    # Siebel frequently populates Cancel Date == End Date on normally expired rows;
    # only treat as early cancellation when Cancel Date precedes End Date and status != Active/Expired.
    if (
        cancel_dt is not None
        and st not in ("active", "expired")
        and (end_dt is None or cancel_dt < end_dt)
    ):
        return TermEvaluation(state="cancelled", start_date=start_dt, end_date=end_dt)

    if st == "pending":
        if start_dt is not None and start_dt <= ref + timedelta(days=pending_window_days):
            return TermEvaluation(state="pending_soon", start_date=start_dt, end_date=end_dt)
        return TermEvaluation(state="unknown", start_date=start_dt, end_date=end_dt)

    # Check explicit end date regardless of stale status label
    if end_dt is not None:
        if end_dt < ref:
            days_exp = (ref - end_dt).days
            grace_end = add_calendar_months(end_dt, grace_months)
            if ref <= grace_end:
                return TermEvaluation(
                    state="grace_period",
                    start_date=start_dt,
                    end_date=end_dt,
                    days_expired=days_exp,
                    grace_until=grace_end,
                    grace_days_remaining=(grace_end - ref).days,
                )
            return TermEvaluation(
                state="expired",
                start_date=start_dt,
                end_date=end_dt,
                days_expired=days_exp,
                grace_until=grace_end,
                grace_days_remaining=0,
            )
        if st == "active" or (start_dt is None or start_dt <= ref):
            return TermEvaluation(state="active", start_date=start_dt, end_date=end_dt)

    if st == "active":
        return TermEvaluation(state="active", start_date=start_dt, end_date=end_dt)
    if st == "expired":
        return TermEvaluation(state="expired", start_date=start_dt, end_date=end_dt)
    return TermEvaluation(state="unknown", start_date=start_dt, end_date=end_dt)


def normalize_service_hours(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    low = s.lower().replace(" ", "")
    if "24x7" in low or "24*7" in low or "7x24" in low:
        return "24x7"
    if "8x5" in low or "5x8" in low:
        return "8x5"
    if "sun-thu" in low or "8am-5pm" in low:
        return f"8x5 ({s})"
    return s


def service_hours_rank(raw: str) -> int:
    norm = normalize_service_hours(raw).lower()
    if "24x7" in norm:
        return 3
    if "8x5" in norm:
        return 2
    if norm:
        return 1
    return 0


def check_site_time_against_hours(service_hours: str, current_site_time: str) -> str:
    """Return a concise note on SLA hours vs site local time."""
    norm = normalize_service_hours(service_hours)
    if not norm:
        return "Service hours not listed; verify on agreement."
    if norm == "24x7":
        return "24x7 coverage."
    if "8x5" in norm.lower():
        if not current_site_time:
            return f"{norm} business-hours coverage."
        dt: datetime | None = None
        for fmt in ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %H:%M:%S"):
            try:
                dt = datetime.strptime(current_site_time.strip(), fmt)
                break
            except ValueError:
                continue
        if dt is None:
            return f"{norm} coverage (site time: {current_site_time})."
        is_sun_thu = "sun-thu" in norm.lower()
        wd = dt.weekday()
        in_day = (wd in (6, 0, 1, 2, 3)) if is_sun_thu else (wd in (0, 1, 2, 3, 4))
        in_hour = 8 <= dt.hour < 17
        day_label = "Sun-Thu" if is_sun_thu else "Mon-Fri"
        if in_day and in_hour:
            return f"{norm} ({day_label} 08:00-17:00) — site time {current_site_time} is within hours."
        return f"{norm} ({day_label} 08:00-17:00) — site time {current_site_time} is outside business hours."
    return f"Service hours: {norm}."

"""Service scope & capability evaluation against Asset Entitlements and Site Agreements."""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from app.config_loader import AppConfig
from app.engine.term_evaluator import (
    evaluate_term,
    normalize_service_hours,
    service_hours_rank,
)
from app.models import AssetSummary, SiteAgreement
from app.parsers.html_utils import parse_report_date

# Map exact assetdetails.aspx `Entlmnt Name` / `Type` to internal capability IDs
ASSET_ENTITLEMENT_TO_CAPABILITIES: list[tuple[str, list[str]]] = [
    (r"fault\s*management|remote\s*helpline|break/fix|system\s*restart|direct\s*backbone", ["break_fix"]),
    (r"parts/media\s*replacement|\bparts\b|return\s*&\s*replace|return\s*&\s*repair|warranty.*replace|managed\s*spares", ["parts_replacement"]),
    (r"on-?\s*site\s*support|tech\s*on-?\s*site|preventative\s*mtce\s*onsite|dedicated\s*technician", ["onsite_support"]),
    (r"password\s*reset|password\s*change", ["password_reset"]),
    (r"faq/general|consultation|technical\s*consulting", ["faq_consultation"]),
    (r"access\s*to\s*patches|patch\s*push|\bupdates\b|pcn/psn|firmware|service\s*pack", ["updates_patches"]),
    (r"\bupgrades\b|software\s*release\s*management", ["upgrades"]),
    (r"alarming|alarm\s*management|offboard\s*alarm|system\s*health\s*check", ["alarm_health"]),
    (r"provisioning|simple\s*admin|macd|change\s*management", ["provisioning_mac"]),
    (r"installation|implementation|aps\s*day\s*1", ["installation_impl"]),
    (r"professional\s*service|custom\s*appl", ["custom_app_ps"]),
]

STATE_PRIORITY = {
    "active": 4,
    "grace_period": 3,
    "pending_soon": 2,
    "expired": 1,
    "cancelled": 0,
    "unknown": 0,
}

CAPABILITY_LABELS = {
    "break_fix": "Break/Fix",
    "parts_replacement": "Parts Replacement",
    "onsite_support": "On-Site Support",
    "password_reset": "Password Reset",
    "faq_consultation": "Consultation / FAQ",
    "updates_patches": "Patches / Updates",
    "upgrades": "Major Upgrades",
    "alarm_health": "Alarming / Health",
    "provisioning_mac": "Provisioning / MAC",
    "installation_impl": "Installation / Impl",
    "custom_app_ps": "Custom App / PS",
}


def capabilities_for_asset_entitlement(ent_name: str, ent_type: str) -> list[str]:
    caps: list[str] = []
    combined = f"{ent_name} {ent_type}".strip()
    for pat, cap_list in ASSET_ENTITLEMENT_TO_CAPABILITIES:
        if re.search(pat, combined, re.I):
            for c in cap_list:
                if c not in caps:
                    caps.append(c)
    # Also map Type = 'On- Site Support' or 'Parts' directly
    et = (ent_type or "").lower()
    if "on-" in et and "site" in et and "onsite_support" not in caps:
        caps.append("onsite_support")
    if et.strip() == "parts" and "parts_replacement" not in caps:
        caps.append("parts_replacement")
    return caps


def capabilities_for_agreement(ag: SiteAgreement, cfg: AppConfig) -> list[str]:
    """Infer capabilities for a SiteAgreement using declarative policy.json rules."""
    text = f"{ag.agree_name} {ag.agree_code} {ag.svc_mat_desc}"
    caps: list[str] = []
    for rule in cfg.policy.get("agreement_capability_rules", []):
        if re.search(rule["pattern"], text, re.I):
            for c in rule.get("capabilities", []):
                if c not in caps:
                    caps.append(c)
            # First specific rule match wins for clear tiers, except allow Parts/Onsite add-ons
            break
    # Explicit fallback signals in Svc Mat Desc
    desc_u = f"{ag.agree_name} {ag.svc_mat_desc}".upper()
    if ("ON-SITE" in desc_u or "ONSITE" in desc_u) and "onsite_support" not in caps:
        caps.append("onsite_support")
    if ("PARTS" in desc_u or "PART RPL" in desc_u or re.search(r"\bAPR\b", desc_u)) and "parts_replacement" not in caps:
        caps.append("parts_replacement")
    if "UPG ADV" in desc_u or "+UA" in desc_u:
        if "upgrades" not in caps:
            caps.append("upgrades")
    return caps


def evaluate_capabilities(
    assets: list[AssetSummary],
    matched_agreements: list[SiteAgreement],
    cfg: AppConfig,
    *,
    reference_date: date | None = None,
) -> dict[str, dict[str, Any]]:
    """Aggregate best known coverage state for every capability across assets and agreements."""
    ref = reference_date or date.today()
    grace_months = int(cfg.policy.get("grace_period_calendar_months", 2))
    pending_days = int(cfg.policy.get("pending_start_window_days", 30))

    best: dict[str, dict[str, Any]] = {}

    def consider(
        cap: str,
        state: str,
        service_hours: str,
        end_date_str: str,
        source: str,
        source_level: str,
        days_expired: int | None = None,
        grace_until: str = "",
        grace_days_remaining: int | None = None,
        agree_num: str = "",
        entitlement_type: str = "",
        asset_num: str = "",
        asset_url: str = "",
    ) -> None:
        if entitlement_type.upper() == "NO ASSETS NOT SITEWIDE":
            return
        cand_prio = STATE_PRIORITY.get(state, 0)
        cand_hrs = service_hours_rank(service_hours)
        cand_end = parse_report_date(end_date_str) or date(1900, 1, 1)
        cand_lvl = 2 if source_level == "asset" else 1
        cand_key = (cand_prio, cand_lvl, cand_hrs, cand_end)

        cur = best.get(cap)
        if cur is None or cand_key > cur["_sort_key"]:
            best[cap] = {
                "_sort_key": cand_key,
                "capability": cap,
                "label": CAPABILITY_LABELS.get(cap, cap),
                "state": state,
                "service_hours": normalize_service_hours(service_hours),
                "end_date": end_date_str,
                "source": source,
                "source_level": source_level,
                "days_expired": days_expired,
                "grace_until": grace_until,
                "grace_days_remaining": grace_days_remaining,
                "agree_num": agree_num,
                "asset_num": asset_num,
                "asset_url": asset_url,
            }

    # 1. Evaluate exact asset entitlements (highest fidelity!)
    for asset in assets:
        for ent in asset.entitlements:
            term = evaluate_term(
                ent.status,
                ent.start_date,
                ent.end_date,
                reference_date=ref,
                grace_months=grace_months,
                pending_window_days=pending_days,
            )
            ent.term_state = term.state
            ent.days_expired = term.days_expired
            ent.grace_until = term.grace_until.isoformat() if term.grace_until else ""
            ent.grace_days_remaining = term.grace_days_remaining

            if term.state not in ("active", "grace_period", "pending_soon", "expired"):
                continue
            caps = capabilities_for_asset_entitlement(ent.entitlement_name, ent.entitlement_type)
            for cap in caps:
                consider(
                    cap=cap,
                    state=term.state,
                    service_hours=ent.service_hours,
                    end_date_str=term.end_date.isoformat() if term.end_date else ent.end_date,
                    source=f"{ent.agreement_name} / {ent.entitlement_name} (Asset {asset.asset_num})",
                    source_level="asset",
                    asset_num=asset.asset_num,
                    asset_url=asset.url,
                    days_expired=term.days_expired,
                    grace_until=ent.grace_until,
                    grace_days_remaining=term.grace_days_remaining,
                )

    # 2. Evaluate matched site agreements (fills sitewide, alternate-product, or recently-expired gaps)
    for ag in matched_agreements:
        term = evaluate_term(
            ag.agree_status,
            ag.start_date,
            ag.end_date,
            cancel_date_str=ag.cancel_date,
            reference_date=ref,
            grace_months=grace_months,
            pending_window_days=pending_days,
        )
        ag.term_state = term.state
        ag.days_expired = term.days_expired
        ag.grace_until = term.grace_until.isoformat() if term.grace_until else ""
        ag.grace_days_remaining = term.grace_days_remaining
        ag.capabilities = capabilities_for_agreement(ag, cfg)

        if term.state not in ("active", "grace_period", "pending_soon", "expired"):
            continue
        for cap in ag.capabilities:
            consider(
                cap=cap,
                state=term.state,
                service_hours=ag.service_hours,
                end_date_str=term.end_date.isoformat() if term.end_date else ag.end_date,
                source=f"{ag.agree_name} ({ag.agree_num})",
                source_level="agreement",
                days_expired=term.days_expired,
                grace_until=ag.grace_until,
                grace_days_remaining=term.grace_days_remaining,
                agree_num=ag.agree_num,
                entitlement_type=ag.entitlement_type,
            )

    # Clean internal sort keys
    cleaned: dict[str, dict[str, Any]] = {}
    for cap, info in best.items():
        item = {k: v for k, v in info.items() if k != "_sort_key"}
        cleaned[cap] = item
    return cleaned


def build_scope_matrix(cap_map: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Build the 6-card capability overview shown in the UI."""
    groups = [
        ("break_fix", "Break/Fix", ["break_fix"]),
        ("parts_replacement", "Parts Replacement", ["parts_replacement"]),
        ("onsite_support", "On-Site Support", ["onsite_support"]),
        ("password_reset", "Password Reset", ["password_reset"]),
        ("updates_upgrades", "Updates / Upgrades", ["upgrades", "updates_patches"]),
        ("consultation_mac", "FAQ / MAC / PS", ["faq_consultation", "provisioning_mac", "custom_app_ps"]),
    ]
    matrix: dict[str, dict[str, Any]] = {}
    for key, label, cap_ids in groups:
        chosen = None
        for cid in cap_ids:
            c = cap_map.get(cid)
            if c is None:
                continue
            if chosen is None or STATE_PRIORITY.get(c["state"], 0) > STATE_PRIORITY.get(chosen["state"], 0):
                chosen = c
        if chosen and chosen["state"] in ("active", "grace_period", "pending_soon"):
            matrix[key] = {
                "label": label,
                "state": chosen["state"],
                "service_hours": chosen["service_hours"] or "N/A",
                "end_date": chosen["end_date"],
                "grace_until": chosen.get("grace_until", ""),
                "source": chosen["source"],
            }
        else:
            matrix[key] = {
                "label": label,
                "state": "not_covered",
                "service_hours": "",
                "end_date": chosen["end_date"] if chosen else "",
                "grace_until": "",
                "source": chosen["source"] if chosen else "",
            }
    return matrix

"""Deterministic Billable=Y & No-Contract root-cause diagnostics and Asset Lifecycle (EOMS/EOSS) checks."""
from __future__ import annotations

from datetime import date
from typing import Any

from app.models import AssetSummary, AuditTrailEntry, SRDetails
from app.parsers.html_utils import parse_report_date


def evaluate_asset_lifecycle(assets: list[AssetSummary], reference_date: date | None = None) -> list[str]:
    """Check inspected assets for End of Manufacturer Support (EOMS) and End of Services Support (EOSS)."""
    ref = reference_date or date.today()
    warnings: list[str] = []
    seen: set[str] = set()

    for asset in assets:
        actual_eoss = parse_report_date(asset.actual_eoss_date)
        targeted_eoss = parse_report_date(asset.targeted_eoss_date)
        eoms_hw = parse_report_date(asset.eoms_hw_date)
        eoms_sw = parse_report_date(asset.eoms_sw_date)

        if actual_eoss is not None and actual_eoss < ref:
            msg = f"Asset {asset.asset_num} passed Actual EOSS ({actual_eoss.isoformat()}) — verify EOL contract."
            if msg not in seen:
                seen.add(msg)
                warnings.append(msg)
        elif targeted_eoss is not None and targeted_eoss < ref:
            msg = f"Asset {asset.asset_num} passed Targeted EOSS ({targeted_eoss.isoformat()})."
            if msg not in seen:
                seen.add(msg)
                warnings.append(msg)

        for kind, dt in (("HW", eoms_hw), ("SW", eoms_sw)):
            if dt is not None and dt < ref:
                msg = f"Asset {asset.asset_num} passed {kind} EOMS ({dt.isoformat()}) — no Tier 4 support."
                if msg not in seen:
                    seen.add(msg)
                    warnings.append(msg)

    return warnings


def diagnose_billable_and_coverage(
    sr: SRDetails,
    *,
    verdict: str,
    is_alternate_product: bool,
    asset_match_level: str,
    four_point: dict[str, Any],
    audit_entries: list[AuditTrailEntry],
    service_def: dict[str, Any],
    best_service_hours: str,
    hours_note: str,
    grace_active: bool,
    lifecycle_warnings: list[str],
    site_stats: dict[str, int],
    fetch_warnings: list[str],
) -> dict[str, Any]:
    """Produce concise, deterministic root-cause diagnostics for Billable=Y or non-covered cases."""
    is_billable = sr.billable.upper() == "Y"
    is_credit_risk = sr.credit_risk.upper() == "Y"

    causes: list[dict[str, str]] = []
    fp_steps = four_point.get("steps_map", {}) if four_point else {}
    step0 = (four_point.get("step0_entitled") or "").upper() if four_point else ""

    def add_cause(code: str, reliability: str, title: str, detail: str) -> None:
        if any(c["code"] == code for c in causes):
            return
        causes.append({
            "code": code,
            "reliability": reliability,
            "title": title,
            "detail": detail,
        })

    if fetch_warnings:
        add_cause(
            "incomplete_fetch",
            "verify",
            "Incomplete data fetch (timeout)",
            "; ".join(fetch_warnings),
        )

    alt_assets_4pt = four_point.get("alternate_asset_ids", []) if four_point else []
    sr_missing_asset = not (sr.asset_number or "").strip()
    if is_billable and not is_alternate_product and verdict != "not_covered" and (
        (sr_missing_asset or not sr.agreement_number)
        and (
            asset_match_level in ("exact_asset", "alternate_asset")
            or (fp_steps.get("2") == "Y" and fp_steps.get("4") == "Y")
            or bool(alt_assets_4pt)
        )
    ):
        alt_hint = f" (4-Point asset: {', '.join(alt_assets_4pt)})" if alt_assets_4pt else ""
        if sr_missing_asset:
            add_cause(
                "false_positive_wrong_or_missing_asset",
                "false_positive",
                "No Asset on SR (auto-triggers Billable=Y)",
                f"SR has no Asset filled in, while active coverage exists on this site for the target product{alt_hint}. Copy the matching Asset # from Step 6 and do not quote billing based on Billable=Y alone.",
            )
        else:
            add_cause(
                "false_positive_wrong_or_missing_asset",
                "false_positive",
                "Likely false positive: unentitled or wrong SR asset",
                f"Active coverage exists on this site for the same product{alt_hint}. Do not quote billing based on Billable=Y alone.",
            )
    elif is_billable and sr_missing_asset and not is_alternate_product:
        add_cause(
            "sr_no_asset_filled",
            "verify",
            "No Asset on SR (may auto-trigger Billable=Y)",
            "SR has no Asset filled in, which often causes Siebel to auto-flag Billable=Y. Verify site assets or select the customer's actual Target Product.",
        )

    agree_u = f"{sr.agreement_name} {sr.agreement_code}".upper()
    if is_billable and step0 == "Y" and any(k in agree_u for k in ("CIS CUST APPL", "APS CUST APPL", "PROF SVCS")):
        add_cause(
            "false_positive_ps_agreement_linked",
            "false_positive",
            "Likely false positive: linked to CIS/APS custom agreement",
            f"SR links to {sr.agreement_name} (4-Point Step 0=Y, blank hours), which triggers Siebel Billable=Y. Check site SA agreements.",
        )

    if four_point.get("duplicate_site_has_coverage"):
        add_cause(
            "false_positive_duplicate_site",
            "false_positive",
            "Possible wrong FL: coverage found on Duplicate Site",
            "4-Point Steps 10/13/19 found an active/pending agreement on a duplicate FL. Verify Sold-To / GRT registration.",
        )

    if four_point.get("outside_service_hours") or ("outside business hours" in hours_note.lower()):
        add_cause(
            "outside_service_hours_8x5",
            "verify",
            "Outside 8x5 business hours",
            f"Contract is {best_service_hours or '8x5'}. Verify site timezone or wait for business hours.",
        )

    if four_point.get("service_type_mismatch") or (
        verdict == "not_covered"
        and (
            service_def.get("typically_out_of_scope_on_standard_maint")
            or (
                site_stats.get("active", 0) > 0
                and sr.service_action.lower() in (
                    "on-site support", "parts/media replacement", "out of scope",
                    "simple admin/programming", "change management",
                    "technical consulting", "new installation support",
                )
            )
        )
    ):
        add_cause(
            "scope_mismatch_service_type",
            "genuine",
            "Out of contract scope (service/delivery mismatch)",
            f"Requested '{service_def.get('label', sr.service_action)}' is not included in matched maintenance coverage.",
        )

    if grace_active or four_point.get("expired_lt_60d"):
        add_cause(
            "grace_period_expired",
            "verify",
            "Within 2-month Grace Period",
            "Contract recently expired (<= 2 calendar months). Supportable under grace period; advise renewal.",
        )

    if lifecycle_warnings:
        add_cause(
            "eoss_or_eoms_lifecycle",
            "verify",
            "Lifecycle limit (EOMS / EOSS)",
            " ".join(lifecycle_warnings[:2]),
        )

    if is_credit_risk:
        add_cause(
            "credit_risk_hold",
            "verify",
            "Account Credit Risk = Y",
            "Verify financial credit hold status before proceeding.",
        )

    cert_low = (sr.reported_by_has_cert or "").strip().lower()
    if sr.co_delivery.upper() == "Y" and (cert_low == "no" or cert_low.startswith("no ")):
        add_cause(
            "codelivery_cert_issue",
            "verify",
            "Co-Delivery contact certification = NO",
            "Verify certified BP contact eligibility (clue only; does not prove BP has no certified contacts).",
        )

    bill_audits = [a for a in audit_entries if "BILLABLE" in a.object_name]
    if is_billable and step0 == "Y" and not causes:
        who = bill_audits[0].user_login if bill_audits else "Unknown"
        src = bill_audits[0].audit_src if bill_audits else ""
        add_cause(
            "manual_override_or_conflict",
            "verify",
            "Active contract conflicts with Billable=Y",
            f"4-Point Step 0=Y, but {who} ({src}) set BILLABLE_FLG=Y (Override={sr.override or 'N'}). Confirm with Entitlement team.",
        )

    if verdict == "not_covered" and not causes:
        add_cause(
            "no_valid_contract",
            "genuine",
            "No valid contract found",
            f"Site has {site_stats.get('active', 0)} active and {site_stats.get('grace_period', 0)} grace agreements; none cover this product/service.",
        )

    if not is_billable and not causes:
        return {"shown": False, "flag_trustworthiness": "n/a", "summary": "", "causes": []}

    reliabilities = {c["reliability"] for c in causes}
    if is_billable:
        if "false_positive" in reliabilities:
            trust = "low_likely_false_positive"
            summary = "Billable=Y is likely a false positive — verify matched asset/contract before quoting."
        elif "verify" in reliabilities:
            trust = "medium_needs_verify"
            summary = "Billable=Y requires verification (hours, grace period, credit risk, lifecycle, or override)."
        else:
            trust = "high_likely_genuine"
            summary = "Billable=Y aligns with missing coverage or out-of-scope service."
    else:
        trust = "informational"
        summary = "Key risk alerts for this lookup."

    return {
        "shown": bool(causes),
        "sr_billable_flag": sr.billable or "N",
        "sr_override_flag": sr.override or "N",
        "sr_credit_risk": sr.credit_risk or "N",
        "flag_trustworthiness": trust,
        "summary": summary,
        "causes": causes,
    }

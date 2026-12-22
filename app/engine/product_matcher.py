"""Product & Service Type inference and deterministic matching against Site Assets and Agreements."""
from __future__ import annotations

import re
from typing import Any

from app.config_loader import AppConfig
from app.models import AssetSummary, ProductFamilyBucket, SRDetails, SiteAgreement


def infer_product_id(sr: SRDetails, cfg: AppConfig) -> str:
    """Map SR operational_skill / product description / SE code to a catalog product ID.

    Specific hardware boards and narrow sub-products (e.g. MM717, MM711, WebLM, AAWG,
    CBA, ACCS, CRM Connector, AAMS) are matched BEFORE broad shared Operational Skills
    such as 'Gateways', 'System Manager', or 'Advanced Application Support'.
    """
    skill_low = (sr.operational_skill or "").strip().lower()
    prod_upper = (sr.product or "").upper()
    se_upper = (sr.se_code or "").strip().upper()
    combined = f"{prod_upper} {se_upper}".strip()

    specific_products = [p for p in cfg.products if p.get("specific")]
    general_products = [p for p in cfg.products if not p.get("specific")]

    # 1. Exact SE code or material keyword match on specific hardware/sub-products first
    if se_upper:
        for p in specific_products:
            if se_upper in {s.upper() for s in p.get("se_codes", [])}:
                return p["id"]
    if combined:
        for p in specific_products:
            for pat in p.get("material_keywords", []):
                if re.search(pat, combined, re.I):
                    return p["id"]
    if skill_low:
        for p in specific_products:
            for sk in p.get("op_skills", []):
                if sk.lower() == skill_low:
                    return p["id"]

    # 2. Exact SE code match on general products
    if se_upper:
        for p in general_products:
            if se_upper in {s.upper() for s in p.get("se_codes", [])}:
                return p["id"]

    # 3. Exact Operational Skill match on general products
    if skill_low:
        for p in general_products:
            for sk in p.get("op_skills", []):
                if sk.lower() == skill_low:
                    return p["id"]

    # 4. Substring Operational Skill match
    if skill_low:
        for p in cfg.products:
            for sk in p.get("op_skills", []):
                if sk.lower() in skill_low or skill_low in sk.lower():
                    return p["id"]

    # 5. Keyword regex match on product description / SE code
    if combined:
        for p in general_products:
            for pat in p.get("material_keywords", []):
                if re.search(pat, combined, re.I):
                    return p["id"]

    return "sr_default"


def infer_service_type_and_mode(sr: SRDetails, cfg: AppConfig) -> tuple[str, str]:
    """Map SR Type + Service Action + Entitlement Type to (service_type_id, delivery_mode)."""
    sr_action_low = (sr.service_action or "").strip().lower()
    sr_type_low = (sr.sr_type or "").strip().lower()
    ent_name_low = (sr.entitlement_name or "").strip().lower()
    ent_type_low = (sr.entitlement_type or "").strip().lower()

    # 1. Exact match on Service Action or Entitlement Name
    for candidate in (sr_action_low, ent_name_low):
        if not candidate:
            continue
        for st in cfg.service_types:
            actions = [a.lower() for a in st.get("sr_actions", [])]
            ents = [e.lower() for e in st.get("asset_entitlement_names", [])]
            if candidate in actions or candidate in ents:
                return st["id"], st.get("default_delivery_mode", "remote")

    # 2. Match on SR Type or Entitlement Type
    if "on-site" in ent_type_low or "on- site" in ent_type_low or "onsite" in ent_type_low:
        return "onsite_support", "onsite"
    if "part" in ent_type_low or sr_type_low == "parts":
        return "parts_replacement", "parts"

    for st in cfg.service_types:
        types = [t.lower() for t in st.get("sr_types", [])]
        if sr_type_low and sr_type_low in types:
            return st["id"], st.get("default_delivery_mode", "remote")

    return "break_fix", "remote"


def match_product_buckets(
    buckets: list[ProductFamilyBucket],
    product_def: dict[str, Any] | None,
    fallback_text: str = "",
) -> list[ProductFamilyBucket]:
    """Return flassets.aspx product family buckets relevant to the target product."""
    if not buckets:
        return []
    matched: list[ProductFamilyBucket] = []
    if product_def:
        fams = {f.lower() for f in product_def.get("product_families", [])}
        for b in buckets:
            bfam = b.product_family.lower()
            bgrp = b.product_group.lower()
            blob = b.product_lob.lower()
            if bfam in fams or bgrp in fams or blob in fams:
                matched.append(b)
    if not matched and fallback_text:
        ft = fallback_text.lower()
        for b in buckets:
            if b.product_family.lower() in ft or ft in b.product_family.lower():
                matched.append(b)
    return matched


def asset_product_match_score(
    asset: AssetSummary,
    product_def: dict[str, Any] | None,
    *,
    fallback_keywords: list[str] | None = None,
) -> int:
    """Pure product-identity relevance score (0 means asset does NOT match target product).

    Never includes entitlement or SEID bonuses so unrelated entitled assets in a shared
    Product Family bucket (e.g. CM servers inside Converged Voice when searching SM)
    cannot masquerade as the target product.
    """
    op_skill = (asset.operational_skill or "").strip()
    op_upper = op_skill.upper()
    se_upper = (asset.se_code or "").strip().upper()
    desc_text = f"{asset.product_desc} {se_upper}".upper()
    full_text = f"{desc_text} {op_upper}".strip()

    score = 0
    if product_def:
        if se_upper and se_upper in {s.upper() for s in product_def.get("se_codes", [])}:
            score += 320
        for sk in product_def.get("op_skills", []):
            sk_u = sk.strip().upper()
            if not sk_u or not op_upper:
                continue
            if sk_u == op_upper:
                score += 300
                break
            if len(sk_u) >= 4 and (sk_u in op_upper or op_upper in sk_u):
                score += 220
                break
        for pat in product_def.get("material_keywords", []):
            if re.search(pat, desc_text, re.I):
                score += 200
                break
    elif fallback_keywords:
        for kw in fallback_keywords:
            if kw and kw.upper() in full_text:
                score += 150
                break
    return score


def score_asset_for_product(
    asset: AssetSummary,
    product_def: dict[str, Any] | None,
    *,
    preferred_asset_num: str = "",
    preferred_seid: str = "",
    fallback_keywords: list[str] | None = None,
) -> int:
    """Deterministically rank candidate assets for a target product.

    Product identity strictly dominates entitlement/SEID bonuses so an actual matching
    asset always outranks unrelated entitled assets in the same Product Family bucket.
    """
    prod_score = asset_product_match_score(asset, product_def, fallback_keywords=fallback_keywords)
    score = prod_score * 10

    if preferred_asset_num and asset.asset_num.lower() == preferred_asset_num.lower():
        score += 10000
    if preferred_seid and asset.seid and asset.seid.lower() == preferred_seid.lower():
        score += 8000

    if asset.asset_entitled.upper() in ("Y", "YES"):
        score += 120
    if asset.site_entitled.upper() in ("Y", "YES"):
        score += 40
    if asset.seid:
        score += 20
    return score


def _matches_other_product_exclusively(
    desc_text: str,
    target_product_def: dict[str, Any] | None,
    cfg: AppConfig | None,
) -> bool:
    """Return True when desc_text explicitly matches another catalog product (not target)."""
    if not cfg or not desc_text.strip():
        return False
    target_id = target_product_def["id"] if target_product_def else ""
    for p in cfg.products:
        if p["id"] == target_id:
            continue
        if any(re.search(pat, desc_text, re.I) for pat in p.get("material_keywords", [])):
            return True
    return False


def match_site_agreements_for_product(
    agreements: list[SiteAgreement],
    product_def: dict[str, Any] | None,
    *,
    sr_agreement_num: str = "",
    matched_agreement_keys_from_assets: set[tuple[str, str]] | None = None,
    matched_agreement_names_from_assets: set[str] | None = None,
    fallback_product_text: str = "",
    use_sr_agreement: bool = True,
    cfg: AppConfig | None = None,
) -> list[SiteAgreement]:
    """Select agreements from flentitlements.aspx relevant to the target product."""
    from app.parsers.html_utils import parse_report_date

    matched: list[SiteAgreement] = []
    asset_agree_keys = {
        (name.upper(), end_iso)
        for name, end_iso in (matched_agreement_keys_from_assets or set())
        if name
    }
    legacy_names = {n.upper() for n in (matched_agreement_names_from_assets or set()) if n}

    for ag in agreements:
        reason = ""
        if use_sr_agreement and sr_agreement_num and ag.agree_num.upper() == sr_agreement_num.upper():
            reason = "Exact SR Agreement # match"
        elif ag.entitlement_type.upper() == "SITEWIDE":
            ag_u = f"{ag.agree_name} {ag.agree_code}".upper()
            is_custom_ps = any(k in ag_u for k in ("APS CUST APPL", "CIS CUST APPL", "PROF SVCS"))
            target_id = product_def["id"] if product_def else ""
            if ag.agree_status.lower() in ("active", "pending") and (not is_custom_ps or target_id == "advanced_aps"):
                reason = "SITEWIDE agreement"
        else:
            desc_text = f"{ag.svc_mat_desc} {ag.agree_name}".upper()
            if product_def:
                for pat in product_def.get("material_keywords", []):
                    if re.search(pat, desc_text, re.I):
                        reason = f"Matches {product_def['label']}"
                        break
            elif fallback_product_text:
                tokens = [t for t in re.split(r"[^A-Za-z0-9]+", fallback_product_text.upper()) if len(t) >= 3]
                if any(t in desc_text for t in tokens[:4]):
                    reason = "Matches SR product keywords"

            # Secondary link from inspected asset entitlements: require exact (Agree Name, End Date)
            # AND never pull in an agreement whose Svc Mat Desc explicitly belongs to another product.
            if not reason and ag.agree_name and not _matches_other_product_exclusively(ag.svc_mat_desc.upper(), product_def, cfg):
                ag_end_dt = parse_report_date(ag.end_date)
                ag_end_iso = ag_end_dt.isoformat() if ag_end_dt else ag.end_date.strip()
                if (ag.agree_name.upper(), ag_end_iso) in asset_agree_keys:
                    reason = f"Linked via asset ({ag.agree_name})"
                elif not asset_agree_keys and ag.agree_name.upper() in legacy_names:
                    reason = f"Linked via asset ({ag.agree_name})"

        if reason:
            ag.match_reason = reason
            matched.append(ag)

    return matched


def summarize_site_covered_products(
    agreements: list[SiteAgreement],
    buckets: list[ProductFamilyBucket],
    cfg: AppConfig,
    *,
    reference_date=None,
) -> list[dict[str, Any]]:
    """Summarize which catalog products have Active or Grace Period contracts at this site.

    Drives the quick-select 'covered products at this site' pills so engineers can
    immediately spot which products the customer actually owns when the SR product is wrong.
    """
    from app.engine.term_evaluator import evaluate_term, normalize_service_hours, service_hours_rank

    grace_months = int(cfg.policy.get("grace_period_calendar_months", 2))
    pending_days = int(cfg.policy.get("pending_start_window_days", 30))

    live_ags: list[tuple[SiteAgreement, str, str]] = []
    for ag in agreements:
        if ag.entitlement_type.upper() == "NO ASSETS NOT SITEWIDE":
            continue
        term = evaluate_term(
            ag.agree_status,
            ag.start_date,
            ag.end_date,
            cancel_date_str=ag.cancel_date,
            reference_date=reference_date,
            grace_months=grace_months,
            pending_window_days=pending_days,
        )
        if term.state in ("active", "grace_period"):
            live_ags.append((ag, term.state, term.end_date.isoformat() if term.end_date else ag.end_date))

    if not live_ags:
        return []

    bucket_fams = {b.product_family.lower() for b in buckets}
    summary: list[dict[str, Any]] = []
    state_rank = {"active": 2, "grace_period": 1}

    for p in cfg.products:
        pats = p.get("material_keywords", [])
        best_state = ""
        best_hrs = ""
        best_end = ""
        count = 0
        for ag, st, end_iso in live_ags:
            if ag.entitlement_type.upper() == "SITEWIDE":
                continue
            text = f"{ag.svc_mat_desc} {ag.agree_name}".upper()
            if any(re.search(pat, text, re.I) for pat in pats):
                count += 1
                if state_rank.get(st, 0) > state_rank.get(best_state, 0):
                    best_state = st
                    best_hrs = normalize_service_hours(ag.service_hours)
                    best_end = end_iso
                elif st == best_state:
                    if service_hours_rank(ag.service_hours) > service_hours_rank(best_hrs):
                        best_hrs = normalize_service_hours(ag.service_hours)
                    if end_iso > best_end:
                        best_end = end_iso

        if count > 0:
            has_family_assets = any(f.lower() in bucket_fams for f in p.get("product_families", []))
            short_lbl = p["label"].split("(")[0].strip()
            if "(" in p["label"] and ")" in p["label"]:
                abbr = p["label"].split("(")[1].split(")")[0].split("/")[0].strip()
                if len(abbr) <= 10:
                    short_lbl = f"{abbr}"
            summary.append({
                "product_id": p["id"],
                "label": p["label"],
                "short_label": short_lbl,
                "state": best_state,
                "service_hours": best_hrs or "N/A",
                "end_date": best_end,
                "agreement_count": count,
                "has_assets": has_family_assets,
            })

    summary.sort(
        key=lambda x: (state_rank.get(x["state"], 0), 1 if x["has_assets"] else 0, x["agreement_count"]),
        reverse=True,
    )
    return summary[:16]

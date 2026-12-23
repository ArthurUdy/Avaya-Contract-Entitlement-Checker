"""End-to-end deterministic contract lookup orchestrator (concise English output)."""
from __future__ import annotations

import concurrent.futures
from datetime import date, datetime, timezone
from typing import Any

from app.auth.ntlm_client import ReportClient, build_report_url
from app.config_loader import AppConfig
from app.engine.billable_diagnostics import (
    diagnose_billable_and_coverage,
    evaluate_asset_lifecycle,
)
from app.engine.product_matcher import (
    asset_product_match_score,
    infer_product_id,
    infer_service_type_and_mode,
    match_product_buckets,
    match_site_agreements_for_product,
    score_asset_for_product,
    summarize_site_covered_products,
)
from app.engine.scope_evaluator import (
    CAPABILITY_LABELS,
    STATE_PRIORITY,
    build_scope_matrix,
    evaluate_capabilities,
)
from app.engine.term_evaluator import (
    check_site_time_against_hours,
    evaluate_term,
    service_hours_rank,
)
from app.models import AssetSummary, CoDeliveryInfo, ContractCheckResult, SRDetails, SiteAgreement
from app.parsers.assets import (
    parse_agreement_assets,
    parse_asset_details,
    parse_fl_assets_summary,
    parse_fl_product_assets,
)
from app.parsers.case_details import normalize_sr_number, parse_case_details
from app.parsers.codelivery import parse_certified_contacts_bp, parse_codelivery_lookup
from app.parsers.html_utils import parse_report_date
from app.parsers.site_agreements import (
    normalize_fl_number,
    parse_fl_drilldown,
    parse_site_agreements,
)
from app.parsers.validation_audit import (
    parse_audit_trail,
    parse_four_point_validation,
    parse_special_handling_notes,
)


def _short_text(text: str, max_len: int = 32) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rstrip() + "…"


def _dedupe_links(items: list[dict[str, str]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items:
        url = (item.get("url") or "").strip()
        label = (item.get("label") or "").strip()
        if url and url not in seen:
            seen.add(url)
            out.append({"label": label or "Report Page", "url": url})
    return out


def _asset_link_label(asset: AssetSummary, prefix: str = "Asset") -> str:
    desc = _short_text(asset.product_desc or asset.operational_skill, 28)
    return f"{prefix} {asset.asset_num} ({desc})" if desc else f"{prefix} {asset.asset_num}"


def _build_step2_leaf_links(
    inspected_assets: list[AssetSummary],
    target_buckets: list[Any],
    all_buckets: list[Any],
    *,
    sr_agreement_num: str = "",
    sr_agreement_url: str = "",
    fl_assets_url: str = "",
) -> list[dict[str, str]]:
    """Build deepest leaf-level links for Step 2 (Asset Details + Product Family Asset pages)."""
    links: list[dict[str, str]] = []

    # 1. Deepest level: directly inspected Asset Details pages
    for a in inspected_assets:
        if a.url:
            links.append({"label": _asset_link_label(a, "Asset"), "url": a.url})

    # 2. Product-family asset list pages (flproductassets.aspx) where product names are directly visible
    fam_counts: dict[str, int] = {}
    for b in target_buckets:
        fam_counts[b.product_family] = fam_counts.get(b.product_family, 0) + 1
    for b in target_buckets:
        if b.url:
            fam_lbl = b.product_family or b.product_group or b.product_lob or "Product"
            if fam_counts.get(b.product_family, 0) > 1 and b.product_group:
                fam_lbl = f"{b.product_group} / {fam_lbl}"
            cnt = f" ({b.asset_count})" if b.asset_count else ""
            links.append({"label": f"Product Assets: {_short_text(fam_lbl, 34)}{cnt}", "url": b.url})

    # 3. Agreement Assets list (assetagree.aspx) if tied to a real Agreement #
    if sr_agreement_url and sr_agreement_num:
        links.append({"label": f"Agreement Assets ({sr_agreement_num})", "url": sr_agreement_url})

    # 4. If no asset or target bucket matched, expose all site product-family leaf pages (flproductassets.aspx)
    if not links and all_buckets:
        all_fam_counts: dict[str, int] = {}
        for b in all_buckets:
            all_fam_counts[b.product_family] = all_fam_counts.get(b.product_family, 0) + 1
        for b in all_buckets:
            if b.url:
                fam_lbl = b.product_family or b.product_group or b.product_lob or "Product"
                if all_fam_counts.get(b.product_family, 0) > 1 and b.product_group:
                    fam_lbl = f"{b.product_group} / {fam_lbl}"
                cnt = f" ({b.asset_count})" if b.asset_count else ""
                links.append({"label": f"Site Product Assets: {_short_text(fam_lbl, 30)}{cnt}", "url": b.url})

    # 5. Last-resort fallback only when zero leaf pages exist
    if not links and fl_assets_url:
        links.append({"label": "Assets by Product (All)", "url": fl_assets_url})

    return _dedupe_links(links)


def _build_step3_links(matched_agreements: list[SiteAgreement], fl_ent_url: str, fl: str) -> list[dict[str, str]]:
    """Build Step 3 links: matched agreement asset pages + Site Agreements table."""
    links: list[dict[str, str]] = []
    for ag in matched_agreements:
        if ag.term_state in ("active", "grace_period", "pending_soon") and ag.agree_url:
            links.append({
                "label": f"Agreement {ag.agree_num} ({ag.agree_status or ag.term_state})",
                "url": ag.agree_url,
            })
            if len(links) >= 10:
                break
    if fl_ent_url:
        links.append({"label": f"Site Agreements (FL {fl})", "url": fl_ent_url})
    return _dedupe_links(links)


def _build_step4_links(
    required_caps: list[str],
    cap_results: list[dict[str, Any] | None],
    matched_agreements: list[SiteAgreement],
) -> list[dict[str, str]]:
    """Build Step 4 links pointing to exact asset/agreement backing the matched scope."""
    links: list[dict[str, str]] = []
    for cid, rc in zip(required_caps, cap_results):
        if not rc:
            continue
        cap_lbl = CAPABILITY_LABELS.get(cid, cid)
        if rc.get("asset_url"):
            anum = rc.get("asset_num") or "Asset"
            links.append({"label": f"Asset {anum} ({cap_lbl})", "url": rc["asset_url"]})
    if not links:
        for ag in matched_agreements[:5]:
            if ag.term_state in ("active", "grace_period", "pending_soon") and ag.agree_url:
                links.append({"label": f"Agreement {ag.agree_num} ({ag.service_hours or 'SLA'})", "url": ag.agree_url})
    return _dedupe_links(links)


def _build_step5_links(
    *,
    four_point: dict[str, Any] | None = None,
    fp_url: str = "",
    audit_url: str = "",
    has_audit: bool = False,
    codel_url: str = "",
    cert_contacts_url: str = "",
    fl_spec_url: str = "",
    has_spec_notes: bool = False,
) -> list[dict[str, str]]:
    """Build Step 5 deep cross-check links (4-Point, Duplicate Site, Audit, Co-Delivery, Special Handling)."""
    links: list[dict[str, str]] = []
    if four_point and four_point.get("available"):
        if fp_url:
            links.append({"label": "4-Point Validation", "url": fp_url})
        for idx, dlink in enumerate(four_point.get("duplicate_site_links", []), start=1):
            links.append({"label": f"4-Point Duplicate Site #{idx}", "url": dlink})
        for st in four_point.get("steps", []):
            for u in st.get("links", []):
                if "fourpointentitlementvalidationdetails.aspx" in u.lower():
                    links.append({"label": f"4-Point Step {st.get('step', '?')} Details", "url": u})
    if has_audit and audit_url:
        links.append({"label": "SR Audit Trail", "url": audit_url})
    if codel_url:
        links.append({"label": "Co-Delivery Lookup", "url": codel_url})
    if cert_contacts_url:
        links.append({"label": "BP Certified Contacts", "url": cert_contacts_url})
    if has_spec_notes and fl_spec_url:
        links.append({"label": "Special Handling Notes", "url": fl_spec_url})
    return _dedupe_links(links)


def _collect_verdict_asset_links(
    verdict: str,
    cap_results: list[dict[str, Any] | None],
    inspected_assets: list[AssetSummary],
    matched_agreements: list[SiteAgreement],
    *,
    four_point: dict[str, Any] | None = None,
    ref_date: date,
    grace_months: int,
    pending_days: int,
) -> list[dict[str, str]]:
    """Collect direct Asset Details links for Step 6 whenever covered or suspected."""
    if verdict not in ("covered", "grace_period", "conditional"):
        return []

    links: list[dict[str, str]] = []
    by_num = {a.asset_num.lower(): a for a in inspected_assets}

    # 1. Exact assets that directly satisfied the requested capabilities
    for c in cap_results:
        if c and c.get("asset_url"):
            anum = c.get("asset_num") or "Asset"
            obj = by_num.get(anum.lower())
            lbl = _asset_link_label(obj, "Asset Details") if obj else f"Asset Details {anum}"
            links.append({"label": lbl, "url": c["asset_url"]})

    # 2. Inspected assets with any live (active / grace / pending) entitlement
    for a in inspected_assets:
        has_live = any(
            evaluate_term(
                e.status, e.start_date, e.end_date,
                reference_date=ref_date, grace_months=grace_months, pending_window_days=pending_days,
            ).state in ("active", "grace_period", "pending_soon")
            for e in a.entitlements
        )
        if has_live and a.url:
            links.append({"label": _asset_link_label(a, "Asset Details"), "url": a.url})

    # 3. 4-Point alternate asset links if still empty
    if not links and four_point:
        for aid in four_point.get("alternate_asset_ids", []):
            links.append({"label": f"Asset Details {aid}", "url": build_report_url(f"assetdetails.aspx?asset={aid}")})

    # 4. Any inspected asset (e.g., conditional/verify) if still empty
    if not links:
        for a in inspected_assets:
            if a.url:
                links.append({"label": _asset_link_label(a, "Asset Details"), "url": a.url})

    # 5. Agreement / Duplicate Site fallback if site-agreement-only or duplicate-site conditional
    if not links:
        for ag in matched_agreements:
            if ag.term_state in ("active", "grace_period", "pending_soon") and ag.agree_url:
                links.append({"label": f"Agreement Assets ({ag.agree_num})", "url": ag.agree_url})
        if four_point:
            for idx, dlink in enumerate(four_point.get("duplicate_site_links", []), start=1):
                links.append({"label": f"Duplicate Site #{idx}", "url": dlink})

    return _dedupe_links(links)[:15]


def _collect_recommended_assets(
    inspected_assets: list[AssetSummary],
    direct_cands: list[AssetSummary],
    *,
    product_def: dict[str, Any] | None,
    fallback_keywords: list[str] | None = None,
    ref_date: date,
    grace_months: int,
    pending_days: int,
) -> list[dict[str, str]]:
    """Collect ONLY matching entitled target-product assets (never unrelated products)."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()

    def matches_target(a: AssetSummary) -> bool:
        return asset_product_match_score(a, product_def, fallback_keywords=fallback_keywords) > 0

    for a in inspected_assets:
        anum = (a.asset_num or "").strip()
        if not anum or anum.lower() in seen or not matches_target(a):
            continue
        best_state = ""
        best_rank = 0
        for e in a.entitlements:
            t = evaluate_term(
                e.status, e.start_date, e.end_date,
                reference_date=ref_date, grace_months=grace_months, pending_window_days=pending_days,
            )
            rank = STATE_PRIORITY.get(t.state, 0)
            if t.state in ("active", "grace_period", "pending_soon") and rank > best_rank:
                best_rank = rank
                best_state = t.state
        if best_state:
            seen.add(anum.lower())
            out.append({
                "asset_num": anum,
                "product_desc": _short_text(a.product_desc or a.operational_skill, 42),
                "url": a.url or "",
                "state": best_state,
            })

    for a in direct_cands:
        anum = (a.asset_num or "").strip()
        if not anum or anum.lower() in seen or not matches_target(a):
            continue
        if (a.asset_entitled or "").strip().upper() == "Y":
            seen.add(anum.lower())
            out.append({
                "asset_num": anum,
                "product_desc": _short_text(a.product_desc or a.operational_skill, 42),
                "url": a.url or "",
                "state": "entitled",
            })
        if len(out) >= 20:
            break

    state_rank_map = {"active": 4, "grace_period": 3, "pending_soon": 2, "entitled": 1}
    out.sort(key=lambda x: (-state_rank_map.get(x.get("state", ""), 0), x.get("asset_num", "")))
    return out[:20]


class ContractCheckOrchestrator:
    def __init__(self, config: AppConfig) -> None:
        self.cfg = config

    def load_sr(self, client: ReportClient, raw_sr_number: str) -> SRDetails:
        sr_num = normalize_sr_number(raw_sr_number)
        url = build_report_url(f"casedetails.aspx?case_id={sr_num}")
        resp = client.get(url)
        sr = parse_case_details(resp.body, sr_num, url)
        sr.inferred_product_id = infer_product_id(sr, self.cfg)
        st_id, mode_id = infer_service_type_and_mode(sr, self.cfg)
        sr.inferred_service_type_id = st_id
        sr.inferred_delivery_mode = mode_id
        return sr

    def check_contract(
        self,
        client: ReportClient,
        raw_sr_number: str,
        *,
        product_id: str | None = None,
        service_type_id: str | None = None,
        delivery_mode: str | None = None,
        reference_date: date | None = None,
    ) -> ContractCheckResult:
        ref_date = reference_date or date.today()
        sr = self.load_sr(client, raw_sr_number)

        chosen_product_id = (product_id or "").strip() or sr.inferred_product_id or "sr_default"
        is_alternate_product = (
            chosen_product_id != "sr_default"
            and chosen_product_id != sr.inferred_product_id
        )
        query_mode = "alternate_product" if is_alternate_product else "default_sr_product"
        product_def = self.cfg.products_by_id.get(chosen_product_id)
        product_label = (
            product_def["label"]
            if product_def
            else (sr.operational_skill or sr.product or "SR Default Product")
        )

        chosen_service_id = (service_type_id or "").strip() or sr.inferred_service_type_id or "break_fix"
        service_def = self.cfg.service_types_by_id.get(chosen_service_id) or self.cfg.service_types[0]
        chosen_mode_id = (delivery_mode or "").strip() or sr.inferred_delivery_mode or "remote"
        mode_def = self.cfg.delivery_modes_by_id.get(chosen_mode_id) or self.cfg.delivery_modes[0]

        required_caps: list[str] = []
        for c in service_def.get("required_capabilities", []) + mode_def.get("extra_capabilities", []):
            if c not in required_caps:
                required_caps.append(c)

        evidence: list[dict[str, str]] = [{"label": f"SR Report ({sr.sr_number})", "url": sr.url}]
        fetch_warnings: list[str] = []

        fl = sr.site_fl
        fl_ent_url = build_report_url(f"flentitlements.aspx?fl={fl}") if fl else ""
        fl_assets_url = build_report_url(f"flassets.aspx?fl={fl}") if fl else ""
        fl_spec_url = build_report_url(f"flspechand.aspx?fl={fl}") if fl else ""

        if fl_ent_url:
            evidence.append({"label": f"Site Agreements (FL {fl})", "url": fl_ent_url})
        if fl_assets_url:
            evidence.append({"label": f"Assets by Product (FL {fl})", "url": fl_assets_url})

        def tracked_fetch(label: str, url: str, *, critical: bool = False) -> tuple[bool, str]:
            if not url:
                return True, ""
            try:
                r = client.get(url)
                if r.status_code == 200:
                    return True, r.body
                if critical:
                    fetch_warnings.append(f"{label} returned HTTP {r.status_code}.")
                return False, ""
            except Exception as exc:
                if critical:
                    fetch_warnings.append(f"{label} timed out/failed (retry recommended): {exc}")
                return False, ""

        tasks: dict[str, tuple[str, str, bool]] = {}
        if fl_ent_url:
            tasks["fl_ent"] = ("Site Agreements", fl_ent_url, True)
        if fl_assets_url:
            tasks["fl_assets"] = ("Assets by Product", fl_assets_url, False)
        if not is_alternate_product and sr.asset_url:
            tasks["sr_asset"] = (f"SR Asset ({sr.asset_number})", sr.asset_url, True)
            evidence.append({"label": f"SR Asset Details ({sr.asset_number})", "url": sr.asset_url})
        if not is_alternate_product and sr.agreement_url and sr.agreement_number:
            tasks["sr_agree_assets"] = (f"Agreement Assets ({sr.agreement_number})", sr.agreement_url, False)
            evidence.append({"label": f"Agreement Assets ({sr.agreement_number})", "url": sr.agreement_url})

        need_validation = (
            sr.billable.upper() == "Y"
            or sr.override.upper() == "Y"
            or not sr.agreement_number
            or sr.agreement_status.upper() not in ("", "ACTIVE")
        )
        fp_url = build_report_url(f"fourpointentitlementvalidation.aspx?sr_num={sr.sr_number}")
        audit_url = build_report_url(f"audittrail.aspx?sr_num={sr.sr_number}")
        if need_validation:
            tasks["fourpoint"] = ("4-Point Validation", fp_url, False)
            tasks["audit"] = ("Audit Trail", audit_url, False)
            evidence.append({"label": "4-Point Validation", "url": fp_url})
            evidence.append({"label": "SR Audit Trail", "url": audit_url})
            if fl_spec_url:
                tasks["spechand"] = ("Special Handling Notes", fl_spec_url, False)
                evidence.append({"label": "Special Handling Notes", "url": fl_spec_url})

        pages: dict[str, str] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
            futs = {
                ex.submit(tracked_fetch, lbl, url, critical=crit): key
                for key, (lbl, url, crit) in tasks.items()
            }
            for fut in concurrent.futures.as_completed(futs):
                _, body = fut.result()
                pages[futs[fut]] = body

        site_agreements = parse_site_agreements(pages.get("fl_ent", ""))
        fl_buckets = parse_fl_assets_summary(pages.get("fl_assets", ""))
        four_point = parse_four_point_validation(pages.get("fourpoint", "")) if "fourpoint" in pages else {}
        audit_entries = parse_audit_trail(pages.get("audit", "")) if "audit" in pages else []
        spec_notes = parse_special_handling_notes(pages.get("spechand", "")) if "spechand" in pages else []

        for idx_lnk, dlink in enumerate(four_point.get("duplicate_site_links", [])[:3], start=1):
            evidence.append({"label": f"Duplicate Site #{idx_lnk}", "url": dlink})

        grace_months = int(self.cfg.policy.get("grace_period_calendar_months", 2))
        pending_days = int(self.cfg.policy.get("pending_start_window_days", 30))

        def asset_has_live_entitlement(asset: AssetSummary) -> bool:
            return any(
                evaluate_term(
                    e.status, e.start_date, e.end_date,
                    reference_date=ref_date, grace_months=grace_months, pending_window_days=pending_days,
                ).state in ("active", "grace_period", "pending_soon")
                for e in asset.entitlements
            )

        site_stats = {"total": len(site_agreements), "active": 0, "grace_period": 0, "expired": 0, "cancelled": 0, "pending": 0}
        for ag in site_agreements:
            t = evaluate_term(
                ag.agree_status, ag.start_date, ag.end_date,
                cancel_date_str=ag.cancel_date, reference_date=ref_date,
                grace_months=grace_months, pending_window_days=pending_days,
            )
            if t.state == "active":
                site_stats["active"] += 1
            elif t.state == "grace_period":
                site_stats["grace_period"] += 1
            elif t.state == "pending_soon":
                site_stats["pending"] += 1
            elif t.state == "cancelled":
                site_stats["cancelled"] += 1
            elif t.state == "expired":
                site_stats["expired"] += 1

        inspected_assets: list[AssetSummary] = []
        sr_asset_confirmed_in_agreement = False
        sr_asset_has_live = False

        if not is_alternate_product and pages.get("sr_asset"):
            sr_asset_obj = parse_asset_details(pages["sr_asset"], sr.asset_number, sr.asset_url)
            inspected_assets.append(sr_asset_obj)
            sr_asset_has_live = asset_has_live_entitlement(sr_asset_obj)
            if pages.get("sr_agree_assets"):
                for row in parse_agreement_assets(pages["sr_agree_assets"]):
                    if row.asset_num.lower() == sr.asset_number.lower() or (
                        sr.seid and row.seid and row.seid.lower() == sr.seid.lower()
                    ):
                        sr_asset_confirmed_in_agreement = True
                        break

        # Follow 4-Point alternate asset links when present
        if not is_alternate_product and four_point.get("alternate_asset_ids"):
            seen_anums = {a.asset_num.lower() for a in inspected_assets}
            alt_to_fetch = [aid for aid in four_point["alternate_asset_ids"] if aid.lower() not in seen_anums][:3]
            if alt_to_fetch:
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
                    alt_futs = {}
                    for aid in alt_to_fetch:
                        aurl = build_report_url(f"assetdetails.aspx?asset={aid}")
                        evidence.append({"label": f"4-Point Asset ({aid})", "url": aurl})
                        alt_futs[ex.submit(tracked_fetch, f"4-Point Asset {aid}", aurl)] = (aid, aurl)
                    for fut in concurrent.futures.as_completed(alt_futs):
                        aid, aurl = alt_futs[fut]
                        ok, body = fut.result()
                        if ok and body:
                            alt_a = parse_asset_details(body, aid, aurl)
                            if product_def and asset_product_match_score(alt_a, product_def) == 0:
                                continue
                            inspected_assets.append(alt_a)

        sr_missing_asset = not (sr.asset_number or "").strip()
        any_live_inspected = any(asset_has_live_entitlement(a) for a in inspected_assets)
        need_site_asset_search = is_alternate_product or (not any_live_inspected)
        need_extra_no_asset_scan = sr_missing_asset and (not need_site_asset_search) and len(inspected_assets) < 2
        target_buckets = (
            match_product_buckets(
                fl_buckets, product_def, fallback_text=f"{sr.operational_skill} {sr.product}",
            )
            if fl_buckets
            else []
        )

        direct_cands: list[AssetSummary] = []
        if (need_site_asset_search or need_extra_no_asset_scan) and target_buckets:
            candidate_assets: list[AssetSummary] = []
            max_b = 3 if need_site_asset_search else 2
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
                bucket_futs = [ex.submit(tracked_fetch, f"Family {b.product_family}", b.url) for b in target_buckets[:max_b] if b.url]
                for fut in concurrent.futures.as_completed(bucket_futs):
                    ok, body = fut.result()
                    if ok and body:
                        candidate_assets.extend(parse_fl_product_assets(body))

            seen_anum = {a.asset_num.lower() for a in inspected_assets}
            unique_cands = [a for a in candidate_assets if a.asset_num.lower() not in seen_anum]
            fallback_kws = [t for t in (sr.operational_skill, sr.se_code) if t]
            scored = sorted(
                unique_cands,
                key=lambda a: score_asset_for_product(
                    a, product_def,
                    preferred_asset_num="" if is_alternate_product else sr.asset_number,
                    preferred_seid="" if is_alternate_product else sr.seid,
                    fallback_keywords=fallback_kws,
                ),
                reverse=True,
            )
            max_inspect = int(self.cfg.policy.get("max_candidate_assets_to_inspect", 4))
            direct_cands = [
                a for a in scored
                if asset_product_match_score(a, product_def, fallback_keywords=fallback_kws) > 0
            ]
            if need_site_asset_search:
                top_cands = direct_cands[:max_inspect]
                allow_probe = not (product_def and product_def.get("specific") and not product_def.get("op_skills"))
                if not top_cands and allow_probe and scored and target_buckets:
                    # Probe up to 2 entitled candidates in case Product Desc uses an obscure SKU
                    # whose Operational Skill on assetdetails.aspx matches the target product.
                    top_cands = scored[: min(2, max_inspect)]

                if top_cands:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
                        det_futs = {ex.submit(tracked_fetch, f"Asset {a.asset_num}", a.url): a for a in top_cands}
                        for fut in concurrent.futures.as_completed(det_futs):
                            orig = det_futs[fut]
                            ok, body = fut.result()
                            if ok and body:
                                full_a = parse_asset_details(body, orig.asset_num, orig.url)
                                if not full_a.asset_entitled:
                                    full_a.asset_entitled = orig.asset_entitled
                                if not full_a.site_entitled:
                                    full_a.site_entitled = orig.site_entitled
                                if product_def and asset_product_match_score(full_a, product_def) == 0:
                                    continue
                                inspected_assets.append(full_a)

        fallback_kws_all = [t for t in (sr.operational_skill, sr.se_code, sr.product) if t]
        recommended_assets = _collect_recommended_assets(
            inspected_assets,
            direct_cands,
            product_def=product_def,
            fallback_keywords=fallback_kws_all,
            ref_date=ref_date,
            grace_months=grace_months,
            pending_days=pending_days,
        )

        lifecycle_warnings = evaluate_asset_lifecycle(inspected_assets, reference_date=ref_date)
        site_covered_products = summarize_site_covered_products(site_agreements, fl_buckets, self.cfg, reference_date=ref_date)

        asset_agree_keys: set[tuple[str, str]] = set()
        for a in inspected_assets:
            for e in a.entitlements:
                if e.agreement_name and e.status.lower() in ("active", "expired", "pending"):
                    dt = parse_report_date(e.end_date)
                    asset_agree_keys.add((e.agreement_name, dt.isoformat() if dt else e.end_date.strip()))
        matched_agreements = match_site_agreements_for_product(
            site_agreements, product_def,
            sr_agreement_num="" if is_alternate_product else sr.agreement_number,
            matched_agreement_keys_from_assets=asset_agree_keys,
            fallback_product_text=f"{sr.operational_skill} {sr.product}",
            use_sr_agreement=not is_alternate_product,
            cfg=self.cfg,
        )

        cap_map = evaluate_capabilities(inspected_assets, matched_agreements, self.cfg, reference_date=ref_date)
        scope_matrix = build_scope_matrix(cap_map)

        if not is_alternate_product and sr_asset_has_live:
            asset_match_level = "exact_asset"
        elif any(asset_has_live_entitlement(a) for a in inspected_assets):
            asset_match_level = "alternate_asset"
        elif any(a.entitlement_type.upper() == "SITEWIDE" and a.term_state in ("active", "grace_period") for a in matched_agreements):
            asset_match_level = "sitewide"
        elif any(a.entitlement_type.upper() != "NO ASSETS NOT SITEWIDE" and a.term_state in ("active", "grace_period") for a in matched_agreements):
            asset_match_level = "site_agreement_only"
        elif inspected_assets:
            asset_match_level = "unentitled_asset"
        else:
            asset_match_level = "none"

        codel_agreements = [a for a in matched_agreements if a.co_delivery.upper() == "Y" and a.term_state in ("active", "grace_period")]
        is_codel = sr.co_delivery.upper() == "Y" or bool(codel_agreements)
        codel_info = CoDeliveryInfo(
            is_codelivery=is_codel,
            fulfilled_by_names=sorted({a.fulfilled_by_name for a in codel_agreements if a.fulfilled_by_name}),
            reported_by_has_cert=sr.reported_by_has_cert,
            bp_link_id=sr.reported_by_bp_link_id,
        )
        cert_low = (sr.reported_by_has_cert or "").strip().lower()
        cert_is_no = cert_low == "no" or cert_low.startswith("no ")
        cert_is_yes = cert_low == "yes" or cert_low.startswith("yes ")
        codel_url = ""
        if is_codel and fl:
            codel_url = build_report_url(f"/details/LookupTool.aspx?fl4={fl}")
            evidence.append({"label": f"Co-Delivery (FL {fl})", "url": codel_url})
            ok_cd, body_cd = tracked_fetch("Co-Delivery", codel_url)
            if ok_cd and body_cd:
                for cr in parse_codelivery_lookup(body_cd):
                    if cr.get("co_delivery_flag", "").upper() == "Y" and cr.get("fulfilled_by_name"):
                        if cr["fulfilled_by_name"] not in codel_info.fulfilled_by_names:
                            codel_info.fulfilled_by_names.append(cr["fulfilled_by_name"])
            if sr.cert_contacts_url:
                evidence.append({"label": "BP Certified Contacts", "url": sr.cert_contacts_url})
                ok_cert, body_cert = tracked_fetch("BP Certified Contacts", sr.cert_contacts_url)
                cert_list = parse_certified_contacts_bp(body_cert) if (ok_cert and body_cert) else []
                if cert_is_no:
                    if cert_list:
                        codel_info.notes.append(f"Contact cert=NO ({len(cert_list)} certified BP contacts listed — verify eligibility).")
                    else:
                        codel_info.notes.append("Contact cert=NO and none listed in BP lookup (clue only — verify).")
                elif cert_is_yes:
                    codel_info.notes.append("Contact certified under BP (Yes).")

        reasons: list[str] = []
        warnings: list[str] = list(fetch_warnings)
        next_actions: list[str] = []

        if sr.credit_risk.upper() == "Y":
            warnings.append("Credit Risk = Y — verify account financial status.")
        if lifecycle_warnings:
            warnings.extend(lifecycle_warnings)

        cap_results = [cap_map.get(c) for c in required_caps]
        states = [c["state"] if c else "not_covered" for c in cap_results]
        covered_caps = [c for c in cap_results if c and c["state"] in ("active", "grace_period", "pending_soon")]

        best_hours = ""
        if covered_caps:
            unique_hours = sorted({c["service_hours"] for c in covered_caps if c["service_hours"]}, key=service_hours_rank, reverse=True)
            best_hours = " / ".join(unique_hours) if unique_hours else "N/A"
            if len(unique_hours) > 1:
                per_cap_hrs = [f"{CAPABILITY_LABELS.get(c['capability'], c['capability'])}: {c['service_hours'] or 'N/A'}" for c in covered_caps]
                warnings.append("Mixed service hours: " + "; ".join(per_cap_hrs) + ".")

        expiration_date = ""
        grace_active = False
        grace_notes: list[str] = []
        if covered_caps:
            exp_dates = [c["end_date"] for c in covered_caps if c.get("end_date")]
            expiration_date = min(exp_dates) if exp_dates else ""
            for c in covered_caps:
                if c["state"] == "grace_period":
                    grace_active = True
                    grace_notes.append(
                        f"{c['label']} expired {c['end_date']} ({c.get('days_expired', '?')}d ago) — Grace Period through {c.get('grace_until', '')} ({c.get('grace_days_remaining', '?')}d left)."
                    )
        else:
            expired_caps = [c for c in cap_results if c and c.get("end_date")]
            if expired_caps:
                expiration_date = max(c["end_date"] for c in expired_caps)

        all_active = bool(states) and all(s == "active" for s in states)
        all_active_or_grace = bool(states) and all(s in ("active", "grace_period") for s in states)
        any_pending = any(s == "pending_soon" for s in states)
        missing_caps = [
            CAPABILITY_LABELS.get(c_id, c_id)
            for c_id, res in zip(required_caps, cap_results)
            if not res or res["state"] not in ("active", "grace_period", "pending_soon")
        ]

        billable_conflict = (not is_alternate_product) and sr.billable.upper() == "Y"
        only_no_assets_agreements = (
            bool(matched_agreements)
            and all(a.entitlement_type.upper() == "NO ASSETS NOT SITEWIDE" for a in matched_agreements if a.term_state in ("active", "grace_period"))
            and any(a.term_state in ("active", "grace_period") for a in matched_agreements)
        )
        if only_no_assets_agreements:
            warnings.append("Matched agreement is NO ASSETS NOT SITEWIDE (unlinked — not asset coverage).")

        if not is_alternate_product and sr.asset_number and sr.agreement_number and sr_asset_confirmed_in_agreement:
            reasons.append(f"Asset {sr.asset_number} confirmed under Agreement {sr.agreement_number}.")
        elif asset_match_level == "alternate_asset":
            reasons.append(f"Entitled asset found on FL {fl} for {product_label} ({len(inspected_assets)} inspected).")
        elif asset_match_level == "sitewide":
            reasons.append(f"Active SITEWIDE agreement on FL {fl}.")
        elif asset_match_level == "site_agreement_only":
            warnings.append("Site agreement found, but no specific Asset ID / SEID bound — verify device.")
        elif asset_match_level == "unentitled_asset":
            reasons.append(f"Checked {len(inspected_assets)} asset(s) — none have active or grace entitlements.")

        critical_fetch_failed = bool(fetch_warnings) and not all_active

        if all_active:
            if billable_conflict:
                verdict, can_support = "conditional", "VERIFY"
                if sr_missing_asset:
                    verdict_title = "Verify (No Asset on SR) — Active Contract Found"
                    verdict_summary = (
                        f"SR has no Asset filled in (often auto-triggers Billable=Y). "
                        f"Active {best_hours or 'SLA'} coverage found for {product_label} (expires {expiration_date or 'N/A'})"
                        + (" — copy a matching Asset # from Step 6 and verify." if recommended_assets else " — check diagnostics below before quoting.")
                    )
                    if recommended_assets:
                        next_actions.append("Copy a matching Asset # in Step 6 (Final Verdict) and populate the SR Asset field.")
                else:
                    verdict_title = "Contract Active — Verify Billable=Y Flag"
                    verdict_summary = f"Active {best_hours or 'SLA'} coverage for {product_label} (expires {expiration_date or 'N/A'}), but SR is flagged Billable=Y. Check diagnostics below before quoting."
                next_actions.append("Review Billable=Y root-cause card and 4-Point/Audit Trail; confirm with Entitlement team if needed.")
            elif asset_match_level == "site_agreement_only":
                verdict, can_support = "conditional", "VERIFY"
                if sr_missing_asset:
                    verdict_title = "Verify (No Asset on SR) — Suspected Site Coverage"
                    verdict_summary = f"SR has no Asset filled in. Active site agreement found for {product_label} ({best_hours}, expires {expiration_date or 'N/A'}), but no bound asset confirmed."
                else:
                    verdict_title = "Suspected Coverage — Verify Asset / SEID"
                    verdict_summary = f"Active site agreement found for {product_label} ({best_hours}, expires {expiration_date or 'N/A'}), but no bound asset confirmed."
                next_actions.append("Confirm customer Asset ID / SEID is registered under the active agreement.")
            elif is_alternate_product:
                verdict, can_support = "covered", "YES"
                verdict_title = f"Covered (Alternate Product: {product_label})"
                verdict_summary = f"Site has active coverage for {product_label} ({best_hours}, expires {expiration_date or 'N/A'})."
                next_actions.append("Update SR Product / Asset ID to match the covered product.")
            else:
                verdict, can_support = "covered", "YES"
                verdict_title = "Covered — Supportable"
                verdict_summary = f"Active coverage for {product_label} ({best_hours or 'SLA'}, expires {expiration_date or 'N/A'}) covering requested service & delivery."
        elif all_active_or_grace and grace_active:
            verdict, can_support = "grace_period", "GRACE_PERIOD"
            verdict_title = "Grace Period — Supportable (<= 2 Months Expired)"
            verdict_summary = " ".join(grace_notes) + " Supportable under 2-month grace period; advise renewal."
            if sr_missing_asset and billable_conflict:
                verdict_summary += " SR has no Asset filled in (may auto-trigger Billable=Y)."
            next_actions.append("Proceed under grace period and notify customer / CSM to renew.")
        elif any_pending and not missing_caps:
            verdict, can_support = "conditional", "VERIFY"
            verdict_title = (
                "Verify (No Asset on SR) — Pending Agreement (< 30 Days)"
                if (sr_missing_asset and billable_conflict)
                else "Pending Agreement (< 30 Days) — Verify"
            )
            verdict_summary = f"Pending agreement starts within 30 days for {product_label}."
            next_actions.append("Verify contract start date / order activation.")
        elif critical_fetch_failed:
            verdict, can_support = "conditional", "VERIFY"
            verdict_title = "Incomplete Fetch — Retry"
            verdict_summary = "Site agreements timed out (large site). Retry query or check Report links directly."
            next_actions.append("Click Check Contract again or open Site Agreements link below.")
        elif four_point.get("duplicate_site_has_coverage"):
            verdict, can_support = "conditional", "VERIFY"
            verdict_title = (
                "Verify (No Asset on SR) — Suspected Duplicate Site Coverage"
                if (sr_missing_asset and billable_conflict)
                else "Suspected Coverage on Duplicate Site — Verify"
            )
            verdict_summary = f"No contract on FL {fl}, but 4-Point (Steps 10/13/19) found active/pending coverage on a duplicate FL."
            next_actions.append("Open Duplicate Site link below or switch to Site FL mode to verify sibling FL.")
        else:
            verdict, can_support = "not_covered", "NO"
            if service_def.get("typically_out_of_scope_on_standard_maint"):
                verdict_title = "Out of Standard Scope (Typically Billable)"
                verdict_summary = f"{service_def['label']} is outside standard maintenance (missing: {', '.join(missing_caps)})."
            elif any(c and c["state"] == "expired" for c in cap_results):
                verdict_title = "Not Covered — Expired (> 2-Month Grace)"
                verdict_summary = f"Expired on {expiration_date or 'N/A'}, past 2-month grace period (missing: {', '.join(missing_caps)})."
            elif any(c and c["state"] in ("active", "grace_period") for c in cap_results):
                verdict_title = "Not Covered — Service / Delivery Excluded"
                verdict_summary = f"Active contract exists, but excludes: {', '.join(missing_caps)}."
            else:
                verdict_title = "Not Covered — No Contract Found"
                verdict_summary = f"No active or grace-period contract on FL {fl or 'N/A'} for {product_label} ({service_def['label']} / {mode_def['label']})."
            if not is_alternate_product:
                next_actions.append("If customer picked the wrong product, switch Target Product or click a Site Covered Product chip.")
            next_actions.append("Check for Duplicate Site (wrong Sold-To FL) or missing GRT registration.")

        if codel_info.is_codelivery:
            partners = ", ".join(codel_info.fulfilled_by_names) or "see Co-Delivery link"
            warnings.append(f"Co-Delivery (Partner: {partners}). " + " ".join(codel_info.notes))

        hours_note = check_site_time_against_hours(best_hours, sr.current_site_time)
        if "outside business hours" in hours_note.lower():
            warnings.append(hours_note)

        if four_point.get("available"):
            s0 = four_point.get("step0_entitled", "")
            if s0.upper() == "Y":
                reasons.append("4-Point Step 0: SR Is Entitled = Y.")
            elif s0.upper() == "N":
                parts = [f"Step {st['step']}={st['result']}" for st in four_point.get("steps", []) if st["step"] in ("1", "2", "3", "4", "5", "6", "10", "13", "15", "19") and st["result"]]
                reasons.append("4-Point Step 0 = N (" + ", ".join(parts) + ").")

        if spec_notes:
            crit = [n for n in spec_notes if n.get("critical", "").upper() == "Y"]
            warnings.append(f"{len(spec_notes)} Special Handling Note(s) ({len(crit)} Critical).")

        billable_diagnosis = diagnose_billable_and_coverage(
            sr,
            verdict=verdict,
            is_alternate_product=is_alternate_product,
            asset_match_level=asset_match_level,
            four_point=four_point,
            audit_entries=audit_entries,
            service_def=service_def,
            best_service_hours=best_hours,
            hours_note=hours_note,
            grace_active=grace_active,
            lifecycle_warnings=lifecycle_warnings,
            site_stats=site_stats,
            fetch_warnings=fetch_warnings,
        )

        matched_agreements.sort(
            key=lambda a: (
                STATE_PRIORITY.get(a.term_state, 0),
                1 if a.agree_num == sr.agreement_number else 0,
                service_hours_rank(a.service_hours),
                a.end_date,
            ),
            reverse=True,
        )

        contract_status = (
            "Active" if all_active else
            "Grace Period (<= 2 mo)" if grace_active else
            "Pending (< 30d)" if any_pending else
            "Incomplete (Timeout)" if critical_fetch_failed else
            "Duplicate Site (Verify)" if four_point.get("duplicate_site_has_coverage") else
            "Expired" if any(a.term_state == "expired" for a in matched_agreements) else
            "Cancelled" if any(a.term_state == "cancelled" for a in matched_agreements) else
            "None"
        )

        # Build concise 6-step visual trace (ALWAYS shown; leaf-level reference links on every step)
        verdict_asset_links = _collect_verdict_asset_links(
            verdict, cap_results, inspected_assets, matched_agreements,
            four_point=four_point, ref_date=ref_date, grace_months=grace_months, pending_days=pending_days,
        )
        step2_links = _build_step2_leaf_links(
            inspected_assets,
            target_buckets,
            fl_buckets,
            sr_agreement_num="" if is_alternate_product else sr.agreement_number,
            sr_agreement_url="" if is_alternate_product else sr.agreement_url,
            fl_assets_url=fl_assets_url,
        )
        step3_links = _build_step3_links(matched_agreements, fl_ent_url, fl)
        step4_links = _build_step4_links(required_caps, cap_results, matched_agreements)
        step5_links = _build_step5_links(
            four_point=four_point,
            fp_url=fp_url,
            audit_url=audit_url,
            has_audit=bool(audit_entries),
            codel_url=codel_url,
            cert_contacts_url=sr.cert_contacts_url if is_codel else "",
            fl_spec_url=fl_spec_url,
            has_spec_notes=bool(spec_notes),
        )
        # Also enrich bottom evidence links with leaf product-family & asset pages
        for lnk in step2_links:
            evidence.append(lnk)
        evidence = _dedupe_links(evidence)

        s2_status = "pass" if asset_match_level in ("exact_asset", "alternate_asset") else ("warn" if asset_match_level in ("sitewide", "site_agreement_only") else "fail")
        s2_summary = (
            f"Exact SR asset {sr.asset_number}" + (f" verified in Agreement {sr.agreement_number}." if sr_asset_confirmed_in_agreement else ".") if asset_match_level == "exact_asset" else
            f"Matched entitled asset(s) on FL {fl} for {product_label} ({len(inspected_assets)} checked)." if asset_match_level == "alternate_asset" else
            f"Matched SITEWIDE agreement on FL {fl}." if asset_match_level == "sitewide" else
            f"Site agreement matched {product_label}; no specific asset bound." if asset_match_level == "site_agreement_only" else
            f"Checked {len(inspected_assets)} asset(s) — no active/grace entitlements." if asset_match_level == "unentitled_asset" else
            f"No entitled asset found on FL {fl} for {product_label}."
        )

        matched_active = sum(1 for a in matched_agreements if a.term_state == "active")
        matched_grace = sum(1 for a in matched_agreements if a.term_state == "grace_period")
        s3_status = "warn" if critical_fetch_failed else ("pass" if all_active else ("warn" if (grace_active or any_pending) else "fail"))
        s3_summary = (
            "Site agreements fetch timed out — retry required." if critical_fetch_failed else
            f"Site: {site_stats['active']} active, {site_stats['grace_period']} grace, {site_stats['expired']} expired ({site_stats['total']} total). Matched: {matched_active} active, {matched_grace} grace. End: {expiration_date or 'N/A'}."
        )

        cap_bits = []
        for cid, rc in zip(required_caps, cap_results):
            lbl = CAPABILITY_LABELS.get(cid, cid)
            if rc and rc["state"] == "active":
                cap_bits.append(f"{lbl}: Active ({rc['service_hours'] or 'N/A'})")
            elif rc and rc["state"] == "grace_period":
                cap_bits.append(f"{lbl}: Grace ({rc['service_hours'] or 'N/A'}, until {rc.get('grace_until', '')})")
            elif rc and rc["state"] == "pending_soon":
                cap_bits.append(f"{lbl}: Pending")
            else:
                cap_bits.append(f"{lbl}: Not Covered")
        s4_status = "pass" if all_active else ("warn" if (all_active_or_grace or any_pending) else "fail")

        s5_bits: list[str] = []
        s5_warn = False
        if four_point.get("available"):
            s5_bits.append(f"4-Point Step 0={four_point.get('step0_entitled', '-')}")
            if four_point.get("duplicate_site_has_coverage"):
                s5_bits.append("Duplicate Site coverage found")
                s5_warn = True
        if billable_diagnosis.get("shown"):
            s5_bits.append(billable_diagnosis["causes"][0]["title"])
            if sr.billable.upper() == "Y":
                s5_warn = True
        if codel_info.is_codelivery:
            s5_bits.append(f"Co-Delivery=Y (Cert={sr.reported_by_has_cert or 'N/A'})")
            if cert_is_no:
                s5_warn = True
        if lifecycle_warnings:
            s5_bits.append("EOMS/EOSS limit")
            s5_warn = True
        if sr.credit_risk.upper() == "Y":
            s5_bits.append("Credit Risk=Y")
            s5_warn = True
        if not s5_bits:
            s5_bits.append("No Co-Delivery, Duplicate Site, EOMS/EOSS, or Credit Risk issues.")

        verdict_step_status = {"covered": "pass", "grace_period": "warn", "conditional": "warn", "not_covered": "fail"}.get(verdict, "info")

        check_steps: list[dict[str, Any]] = [
            {
                "step": "1",
                "title": "Read SR Details",
                "status": "pass",
                "summary": f"{sr.sr_number} | {sr.account_name or 'N/A'} (FL {fl or 'N/A'}) | Product: {sr.operational_skill or sr.product or 'N/A'} | Asset: {sr.asset_number or 'None'} | Agree: {sr.agreement_number or 'None'} | Billable={sr.billable or 'N'}.",
                "link": sr.url,
                "links": [{"label": f"SR {sr.sr_number}", "url": sr.url}],
            },
            {
                "step": "2",
                "title": "Locate Product & Asset",
                "status": s2_status,
                "summary": s2_summary,
                "link": step2_links[0]["url"] if step2_links else "",
                "links": step2_links,
            },
            {
                "step": "3",
                "title": "Check Site Contracts & Grace Period",
                "status": s3_status,
                "summary": s3_summary,
                "link": step3_links[0]["url"] if step3_links else "",
                "links": step3_links,
            },
            {
                "step": "4",
                "title": "Match Service Scope & SLA Hours",
                "status": s4_status,
                "summary": "; ".join(cap_bits) + f". {hours_note}",
                "link": step4_links[0]["url"] if step4_links else "",
                "links": step4_links,
            },
            {
                "step": "5",
                "title": "Cross-Checks (4-Point / Co-Del / Lifecycle)",
                "status": "warn" if s5_warn else "pass",
                "summary": "; ".join(s5_bits) + ".",
                "link": step5_links[0]["url"] if step5_links else "",
                "links": step5_links,
            },
            {
                "step": "6",
                "title": f"Final Verdict: {verdict_title}",
                "status": verdict_step_status,
                "summary": verdict_summary,
                "link": verdict_asset_links[0]["url"] if verdict_asset_links else "",
                "links": verdict_asset_links,
            },
        ]

        return ContractCheckResult(
            sr_number=sr.sr_number,
            query_mode=query_mode,
            selected_product_id=chosen_product_id,
            selected_product_label=product_label,
            selected_service_type_id=service_def["id"],
            selected_service_type_label=service_def["label"],
            selected_delivery_mode=mode_def["id"],
            checked_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            verdict=verdict,
            verdict_title=verdict_title,
            verdict_summary=verdict_summary,
            can_support=can_support,
            lookup_type="sr",
            site_fl=fl,
            best_service_hours=best_hours or "N/A",
            service_hours_note=hours_note,
            contract_status=contract_status,
            expiration_date=expiration_date or "None",
            grace_period_active=grace_active,
            grace_period_note=" ".join(grace_notes),
            asset_match_level=asset_match_level,
            reasons=reasons,
            warnings=warnings,
            next_actions=next_actions,
            check_steps=check_steps,
            sr=sr.to_dict(),
            scope_matrix=scope_matrix,
            capability_map=cap_map,
            site_covered_products=site_covered_products,
            matched_agreements=[a.to_dict() for a in matched_agreements[:50]],
            matched_assets=[a.to_dict() for a in inspected_assets],
            recommended_assets=recommended_assets,
            site_agreement_stats=site_stats,
            co_delivery=codel_info.to_dict(),
            four_point=four_point,
            billable_diagnosis=billable_diagnosis,
            lifecycle_warnings=lifecycle_warnings,
            fetch_warnings=fetch_warnings,
            audit_trail=[
                {
                    "record_type": e.record_type,
                    "object_name": e.object_name,
                    "old_value": e.old_value,
                    "new_value": e.new_value,
                    "created": e.created,
                    "user_login": e.user_login,
                    "audit_src": e.audit_src,
                }
                for e in audit_entries[:30]
            ],
            special_handling_notes=spec_notes[:15],
            evidence_links=evidence,
        )

    def load_site(
        self,
        client: ReportClient,
        raw_site_fl: str,
        *,
        reference_date: date | None = None,
    ) -> dict[str, Any]:
        """Load basic Site FL metadata and its active/grace covered products summary."""
        fl = normalize_fl_number(raw_site_fl)
        ref_date = reference_date or date.today()
        fldrill_url = build_report_url(f"fldrill.aspx?site_id={fl}")
        fl_ent_url = build_report_url(f"flentitlements.aspx?fl={fl}")
        fl_assets_url = build_report_url(f"flassets.aspx?fl={fl}")

        def safe_get(u: str) -> str:
            try:
                r = client.get(u)
                return r.body if r.status_code == 200 else ""
            except Exception:
                return ""

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
            drill_body = ex.submit(safe_get, fldrill_url).result()
            ent_body = ex.submit(safe_get, fl_ent_url).result()
            assets_body = ex.submit(safe_get, fl_assets_url).result()

        site_info = parse_fl_drilldown(drill_body, fl, fldrill_url)
        site_agreements = parse_site_agreements(ent_body)
        fl_buckets = parse_fl_assets_summary(assets_body)
        if not site_info["account_name"] and site_agreements:
            site_info["account_name"] = site_agreements[0].account
        if not site_info["account_name"] and not site_agreements and not fl_buckets:
            raise ValueError(f"Site FL {fl} not found on report.avaya.com.")

        grace_months = int(self.cfg.policy.get("grace_period_calendar_months", 2))
        pending_days = int(self.cfg.policy.get("pending_start_window_days", 30))
        stats = {"total": len(site_agreements), "active": 0, "grace_period": 0, "expired": 0, "cancelled": 0, "pending": 0}
        for ag in site_agreements:
            t = evaluate_term(
                ag.agree_status, ag.start_date, ag.end_date,
                cancel_date_str=ag.cancel_date, reference_date=ref_date,
                grace_months=grace_months, pending_window_days=pending_days,
            )
            if t.state == "active":
                stats["active"] += 1
            elif t.state == "grace_period":
                stats["grace_period"] += 1
            elif t.state == "pending_soon":
                stats["pending"] += 1
            elif t.state == "cancelled":
                stats["cancelled"] += 1
            elif t.state == "expired":
                stats["expired"] += 1

        covered_products = summarize_site_covered_products(site_agreements, fl_buckets, self.cfg, reference_date=ref_date)
        return {
            "site": site_info,
            "site_agreement_stats": stats,
            "site_covered_products": covered_products,
        }

    def check_site(
        self,
        client: ReportClient,
        raw_site_fl: str,
        *,
        product_id: str,
        service_type_id: str | None = None,
        delivery_mode: str | None = None,
        reference_date: date | None = None,
    ) -> ContractCheckResult:
        """Direct Site FL contract check (no SR required)."""
        fl = normalize_fl_number(raw_site_fl)
        ref_date = reference_date or date.today()
        product_def = self.cfg.products_by_id.get(product_id)
        if not product_def:
            raise ValueError(f"Select a valid product for Site FL lookup: {product_id!r}")
        product_label = product_def["label"]

        chosen_service_id = (service_type_id or "").strip() or "break_fix"
        service_def = self.cfg.service_types_by_id.get(chosen_service_id) or self.cfg.service_types[0]
        chosen_mode_id = (delivery_mode or "").strip() or service_def.get("default_delivery_mode", "remote")
        mode_def = self.cfg.delivery_modes_by_id.get(chosen_mode_id) or self.cfg.delivery_modes[0]

        required_caps: list[str] = []
        for c in service_def.get("required_capabilities", []) + mode_def.get("extra_capabilities", []):
            if c not in required_caps:
                required_caps.append(c)

        fldrill_url = build_report_url(f"fldrill.aspx?site_id={fl}")
        fl_ent_url = build_report_url(f"flentitlements.aspx?fl={fl}")
        fl_assets_url = build_report_url(f"flassets.aspx?fl={fl}")
        fl_spec_url = build_report_url(f"flspechand.aspx?fl={fl}")
        evidence: list[dict[str, str]] = [
            {"label": f"Site Drilldown (FL {fl})", "url": fldrill_url},
            {"label": f"Site Agreements (FL {fl})", "url": fl_ent_url},
            {"label": f"Assets by Product (FL {fl})", "url": fl_assets_url},
            {"label": "Special Handling Notes", "url": fl_spec_url},
        ]
        fetch_warnings: list[str] = []

        def tracked_fetch(label: str, url: str, *, critical: bool = False) -> tuple[bool, str]:
            try:
                r = client.get(url)
                if r.status_code == 200:
                    return True, r.body
                if critical:
                    fetch_warnings.append(f"{label} returned HTTP {r.status_code}.")
                return False, ""
            except Exception as exc:
                if critical:
                    fetch_warnings.append(f"{label} timed out/failed: {exc}")
                return False, ""

        tasks = {
            "drill": ("Site Drilldown", fldrill_url, False),
            "fl_ent": ("Site Agreements", fl_ent_url, True),
            "fl_assets": ("Assets by Product", fl_assets_url, False),
            "spechand": ("Special Handling Notes", fl_spec_url, False),
        }
        pages: dict[str, str] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
            futs = {ex.submit(tracked_fetch, lbl, u, critical=crit): k for k, (lbl, u, crit) in tasks.items()}
            for fut in concurrent.futures.as_completed(futs):
                _, body = fut.result()
                pages[futs[fut]] = body

        site_info = parse_fl_drilldown(pages.get("drill", ""), fl, fldrill_url)
        site_agreements = parse_site_agreements(pages.get("fl_ent", ""))
        fl_buckets = parse_fl_assets_summary(pages.get("fl_assets", ""))
        spec_notes = parse_special_handling_notes(pages.get("spechand", ""))
        if not site_info["account_name"] and site_agreements:
            site_info["account_name"] = site_agreements[0].account

        grace_months = int(self.cfg.policy.get("grace_period_calendar_months", 2))
        pending_days = int(self.cfg.policy.get("pending_start_window_days", 30))
        site_stats = {"total": len(site_agreements), "active": 0, "grace_period": 0, "expired": 0, "cancelled": 0, "pending": 0}
        for ag in site_agreements:
            t = evaluate_term(
                ag.agree_status, ag.start_date, ag.end_date,
                cancel_date_str=ag.cancel_date, reference_date=ref_date,
                grace_months=grace_months, pending_window_days=pending_days,
            )
            if t.state == "active":
                site_stats["active"] += 1
            elif t.state == "grace_period":
                site_stats["grace_period"] += 1
            elif t.state == "pending_soon":
                site_stats["pending"] += 1
            elif t.state == "cancelled":
                site_stats["cancelled"] += 1
            elif t.state == "expired":
                site_stats["expired"] += 1

        site_covered_products = summarize_site_covered_products(site_agreements, fl_buckets, self.cfg, reference_date=ref_date)

        inspected_assets: list[AssetSummary] = []
        direct_cands: list[AssetSummary] = []
        target_buckets = match_product_buckets(fl_buckets, product_def)
        if target_buckets:
            candidate_assets: list[AssetSummary] = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
                bfuts = [ex.submit(tracked_fetch, f"Family {b.product_family}", b.url) for b in target_buckets[:3] if b.url]
                for fut in concurrent.futures.as_completed(bfuts):
                    ok, body = fut.result()
                    if ok and body:
                        candidate_assets.extend(parse_fl_product_assets(body))
            seen_a: set[str] = set()
            uniq_cands = []
            for a in candidate_assets:
                if a.asset_num.lower() not in seen_a:
                    seen_a.add(a.asset_num.lower())
                    uniq_cands.append(a)
            scored = sorted(uniq_cands, key=lambda a: score_asset_for_product(a, product_def), reverse=True)
            max_inspect = int(self.cfg.policy.get("max_candidate_assets_to_inspect", 4))
            direct_cands = [a for a in scored if asset_product_match_score(a, product_def) > 0]
            top_cands = direct_cands[:max_inspect]
            allow_probe = not (product_def and product_def.get("specific") and not product_def.get("op_skills"))
            if not top_cands and allow_probe and scored:
                top_cands = scored[: min(2, max_inspect)]
            if top_cands:
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
                    dfuts = {ex.submit(tracked_fetch, f"Asset {a.asset_num}", a.url): a for a in top_cands}
                    for fut in concurrent.futures.as_completed(dfuts):
                        orig = dfuts[fut]
                        ok, body = fut.result()
                        if ok and body:
                            full_a = parse_asset_details(body, orig.asset_num, orig.url)
                            if asset_product_match_score(full_a, product_def) > 0:
                                inspected_assets.append(full_a)

        recommended_assets = _collect_recommended_assets(
            inspected_assets,
            direct_cands,
            product_def=product_def,
            ref_date=ref_date,
            grace_months=grace_months,
            pending_days=pending_days,
        )

        lifecycle_warnings = evaluate_asset_lifecycle(inspected_assets, reference_date=ref_date)
        asset_agree_keys: set[tuple[str, str]] = set()
        for a in inspected_assets:
            for e in a.entitlements:
                if e.agreement_name and e.status.lower() in ("active", "expired", "pending"):
                    dt = parse_report_date(e.end_date)
                    asset_agree_keys.add((e.agreement_name, dt.isoformat() if dt else e.end_date.strip()))
        matched_agreements = match_site_agreements_for_product(
            site_agreements, product_def,
            matched_agreement_keys_from_assets=asset_agree_keys,
            use_sr_agreement=False,
            cfg=self.cfg,
        )
        cap_map = evaluate_capabilities(inspected_assets, matched_agreements, self.cfg, reference_date=ref_date)
        scope_matrix = build_scope_matrix(cap_map)

        def asset_has_live(a: AssetSummary) -> bool:
            return any(
                evaluate_term(
                    e.status, e.start_date, e.end_date,
                    reference_date=ref_date, grace_months=grace_months, pending_window_days=pending_days,
                ).state in ("active", "grace_period", "pending_soon")
                for e in a.entitlements
            )

        if any(asset_has_live(a) for a in inspected_assets):
            asset_match_level = "alternate_asset"
        elif any(a.entitlement_type.upper() == "SITEWIDE" and a.term_state in ("active", "grace_period") for a in matched_agreements):
            asset_match_level = "sitewide"
        elif any(a.entitlement_type.upper() != "NO ASSETS NOT SITEWIDE" and a.term_state in ("active", "grace_period") for a in matched_agreements):
            asset_match_level = "site_agreement_only"
        elif inspected_assets:
            asset_match_level = "unentitled_asset"
        else:
            asset_match_level = "none"

        codel_ags = [a for a in matched_agreements if a.co_delivery.upper() == "Y" and a.term_state in ("active", "grace_period")]
        codel_info = CoDeliveryInfo(
            is_codelivery=bool(codel_ags),
            fulfilled_by_names=sorted({a.fulfilled_by_name for a in codel_ags if a.fulfilled_by_name}),
        )

        cap_results = [cap_map.get(c) for c in required_caps]
        states = [c["state"] if c else "not_covered" for c in cap_results]
        covered_caps = [c for c in cap_results if c and c["state"] in ("active", "grace_period", "pending_soon")]

        best_hours = ""
        warnings: list[str] = list(fetch_warnings)
        reasons: list[str] = []
        next_actions: list[str] = []

        if site_info.get("credit_risk", "").upper() == "Y":
            warnings.append("Credit Risk = Y — verify account financial status.")
        if lifecycle_warnings:
            warnings.extend(lifecycle_warnings)
        if spec_notes:
            crit = [n for n in spec_notes if n.get("critical", "").upper() == "Y"]
            warnings.append(f"{len(spec_notes)} Special Handling Note(s) ({len(crit)} Critical).")

        if covered_caps:
            unique_hours = sorted({c["service_hours"] for c in covered_caps if c["service_hours"]}, key=service_hours_rank, reverse=True)
            best_hours = " / ".join(unique_hours) if unique_hours else "N/A"
            if len(unique_hours) > 1:
                per_cap_hrs = [f"{CAPABILITY_LABELS.get(c['capability'], c['capability'])}: {c['service_hours'] or 'N/A'}" for c in covered_caps]
                warnings.append("Mixed service hours: " + "; ".join(per_cap_hrs) + ".")

        expiration_date = ""
        grace_active = False
        grace_notes: list[str] = []
        if covered_caps:
            exp_dates = [c["end_date"] for c in covered_caps if c.get("end_date")]
            expiration_date = min(exp_dates) if exp_dates else ""
            for c in covered_caps:
                if c["state"] == "grace_period":
                    grace_active = True
                    grace_notes.append(
                        f"{c['label']} expired {c['end_date']} ({c.get('days_expired', '?')}d ago) — Grace Period through {c.get('grace_until', '')}."
                    )
        else:
            exp_caps = [c for c in cap_results if c and c.get("end_date")]
            if exp_caps:
                expiration_date = max(c["end_date"] for c in exp_caps)

        all_active = bool(states) and all(s == "active" for s in states)
        all_active_or_grace = bool(states) and all(s in ("active", "grace_period") for s in states)
        any_pending = any(s == "pending_soon" for s in states)
        missing_caps = [CAPABILITY_LABELS.get(cid, cid) for cid, res_c in zip(required_caps, cap_results) if not res_c or res_c["state"] not in ("active", "grace_period", "pending_soon")]
        critical_fetch_failed = bool(fetch_warnings) and not all_active

        if all_active:
            if asset_match_level == "site_agreement_only":
                verdict, can_support = "conditional", "VERIFY"
                verdict_title = f"Suspected Coverage on FL {fl} — Verify Asset / SEID"
                verdict_summary = f"Active site agreement for {product_label} ({best_hours}, expires {expiration_date or 'N/A'}), no bound asset confirmed."
            else:
                verdict, can_support = "covered", "YES"
                verdict_title = f"Covered on FL {fl} — Supportable"
                verdict_summary = f"Active coverage on FL {fl} ({site_info['account_name'] or 'N/A'}) for {product_label} ({best_hours}, expires {expiration_date or 'N/A'})."
        elif all_active_or_grace and grace_active:
            verdict, can_support = "grace_period", "GRACE_PERIOD"
            verdict_title = "Grace Period — Supportable (<= 2 Months Expired)"
            verdict_summary = " ".join(grace_notes) + " Supportable under 2-month grace period; advise renewal."
        elif any_pending and not missing_caps:
            verdict, can_support = "conditional", "VERIFY"
            verdict_title = "Pending Agreement (< 30 Days) — Verify"
            verdict_summary = f"Pending agreement starts within 30 days on FL {fl}."
        elif critical_fetch_failed:
            verdict, can_support = "conditional", "VERIFY"
            verdict_title = "Incomplete Fetch — Retry"
            verdict_summary = "Site agreements timed out. Retry or open Site Agreements link."
        else:
            verdict, can_support = "not_covered", "NO"
            if service_def.get("typically_out_of_scope_on_standard_maint"):
                verdict_title = "Out of Standard Scope (Typically Billable)"
                verdict_summary = f"{service_def['label']} is outside standard maintenance (missing: {', '.join(missing_caps)})."
            elif any(c and c["state"] in ("active", "grace_period") for c in cap_results):
                verdict_title = "Not Covered — Service / Delivery Excluded"
                verdict_summary = f"Active contract exists, but excludes: {', '.join(missing_caps)}."
            elif any(c and c["state"] == "expired" for c in cap_results):
                verdict_title = "Not Covered — Expired (> 2-Month Grace)"
                verdict_summary = f"Expired on {expiration_date or 'N/A'}, past 2-month grace period."
            else:
                verdict_title = f"Not Covered on FL {fl} — No Contract Found"
                verdict_summary = f"No active or grace-period contract on FL {fl} for {product_label}."
            if site_covered_products:
                next_actions.append("Click a Site Covered Product chip above to check products owned at this site.")

        hours_note = check_site_time_against_hours(best_hours, "")
        if codel_info.is_codelivery:
            warnings.append(f"Co-Delivery (Partner: {', '.join(codel_info.fulfilled_by_names) or 'see report'}) — verify partner/contact cert.")

        matched_agreements.sort(
            key=lambda a: (STATE_PRIORITY.get(a.term_state, 0), service_hours_rank(a.service_hours), a.end_date),
            reverse=True,
        )

        pseudo_sr = SRDetails(
            sr_number=f"FL-{fl}",
            url=fldrill_url,
            account_name=site_info.get("account_name", ""),
            site_fl=fl,
            site_address=site_info.get("site_address", ""),
            site_country=site_info.get("site_country", ""),
            customer_alias_tier=site_info.get("customer_alias_tier", ""),
            parent_id=site_info.get("parent_id", ""),
            parent_name=site_info.get("parent_name", ""),
            credit_risk=site_info.get("credit_risk", "N"),
            co_delivery="Y" if codel_info.is_codelivery else "N",
            inferred_product_id=product_id,
            inferred_service_type_id=service_def["id"],
            inferred_delivery_mode=mode_def["id"],
        )

        verdict_asset_links = _collect_verdict_asset_links(
            verdict, cap_results, inspected_assets, matched_agreements,
            ref_date=ref_date, grace_months=grace_months, pending_days=pending_days,
        )
        site_step2_links = _build_step2_leaf_links(
            inspected_assets,
            target_buckets,
            fl_buckets,
            fl_assets_url=fl_assets_url,
        )
        site_step3_links = _build_step3_links(matched_agreements, fl_ent_url, fl)
        site_step4_links = _build_step4_links(required_caps, cap_results, matched_agreements)
        site_codel_url = build_report_url(f"/details/LookupTool.aspx?fl4={fl}") if codel_info.is_codelivery else ""
        site_step5_links = _build_step5_links(
            codel_url=site_codel_url,
            fl_spec_url=fl_spec_url,
            has_spec_notes=bool(spec_notes),
        )
        if site_codel_url:
            evidence.append({"label": f"Co-Delivery (FL {fl})", "url": site_codel_url})
        for lnk in site_step2_links:
            evidence.append(lnk)
        evidence = _dedupe_links(evidence)

        cap_bits = [
            f"{CAPABILITY_LABELS.get(cid, cid)}: {'Active (' + (rc['service_hours'] or 'N/A') + ')' if (rc and rc['state'] == 'active') else ('Grace (' + (rc['service_hours'] or 'N/A') + ')' if (rc and rc['state'] == 'grace_period') else 'Not Covered')}"
            for cid, rc in zip(required_caps, cap_results)
        ]
        check_steps: list[dict[str, Any]] = [
            {
                "step": "1",
                "title": "Read Site FL Info",
                "status": "pass",
                "summary": f"FL {fl} | {site_info['account_name'] or 'N/A'} ({site_info['site_country'] or 'N/A'}) | Parent: {site_info['parent_id'] or 'None'} | CreditRisk={site_info['credit_risk'] or 'N'}.",
                "link": fldrill_url,
                "links": [{"label": f"Site FL {fl}", "url": fldrill_url}],
            },
            {
                "step": "2",
                "title": "Locate Product & Asset",
                "status": "pass" if asset_match_level == "alternate_asset" else ("warn" if asset_match_level in ("sitewide", "site_agreement_only") else "fail"),
                "summary": f"Checked {len(inspected_assets)} asset(s) for {product_label} (match: {asset_match_level}).",
                "link": site_step2_links[0]["url"] if site_step2_links else "",
                "links": site_step2_links,
            },
            {
                "step": "3",
                "title": "Check Site Contracts & Grace Period",
                "status": "pass" if all_active else ("warn" if (grace_active or any_pending or critical_fetch_failed) else "fail"),
                "summary": f"Site: {site_stats['active']} active, {site_stats['grace_period']} grace, {site_stats['expired']} expired ({site_stats['total']} total). Matched: {len(matched_agreements)}.",
                "link": site_step3_links[0]["url"] if site_step3_links else "",
                "links": site_step3_links,
            },
            {
                "step": "4",
                "title": "Match Service Scope & SLA Hours",
                "status": "pass" if all_active else ("warn" if all_active_or_grace else "fail"),
                "summary": "; ".join(cap_bits) + f". {hours_note}",
                "link": site_step4_links[0]["url"] if site_step4_links else "",
                "links": site_step4_links,
            },
            {
                "step": "5",
                "title": "Cross-Checks (Co-Del / Lifecycle / Risk)",
                "status": "warn" if (codel_info.is_codelivery or lifecycle_warnings or site_info.get("credit_risk", "").upper() == "Y" or spec_notes) else "pass",
                "summary": "; ".join(warnings[:3]) if warnings else "No Co-Delivery, EOMS/EOSS, or Credit Risk warnings.",
                "link": site_step5_links[0]["url"] if site_step5_links else "",
                "links": site_step5_links,
            },
            {
                "step": "6",
                "title": f"Final Verdict: {verdict_title}",
                "status": {"covered": "pass", "grace_period": "warn", "conditional": "warn", "not_covered": "fail"}.get(verdict, "info"),
                "summary": verdict_summary,
                "link": verdict_asset_links[0]["url"] if verdict_asset_links else "",
                "links": verdict_asset_links,
            },
        ]

        contract_status = (
            "Active" if all_active else
            "Grace Period (<= 2 mo)" if grace_active else
            "Pending (< 30d)" if any_pending else
            "Incomplete (Timeout)" if critical_fetch_failed else
            "Expired" if any(a.term_state == "expired" for a in matched_agreements) else
            "None"
        )

        return ContractCheckResult(
            sr_number=f"FL-{fl}",
            query_mode="site_direct",
            selected_product_id=product_id,
            selected_product_label=product_label,
            selected_service_type_id=service_def["id"],
            selected_service_type_label=service_def["label"],
            selected_delivery_mode=mode_def["id"],
            checked_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            verdict=verdict,
            verdict_title=verdict_title,
            verdict_summary=verdict_summary,
            can_support=can_support,
            lookup_type="site",
            site_fl=fl,
            best_service_hours=best_hours or "N/A",
            service_hours_note=hours_note,
            contract_status=contract_status,
            expiration_date=expiration_date or "None",
            grace_period_active=grace_active,
            grace_period_note=" ".join(grace_notes),
            asset_match_level=asset_match_level,
            reasons=reasons,
            warnings=warnings,
            next_actions=next_actions,
            check_steps=check_steps,
            sr=pseudo_sr.to_dict(),
            scope_matrix=scope_matrix,
            capability_map=cap_map,
            site_covered_products=site_covered_products,
            matched_agreements=[a.to_dict() for a in matched_agreements[:50]],
            matched_assets=[a.to_dict() for a in inspected_assets],
            recommended_assets=recommended_assets,
            site_agreement_stats=site_stats,
            co_delivery=codel_info.to_dict(),
            four_point={},
            billable_diagnosis={},
            lifecycle_warnings=lifecycle_warnings,
            fetch_warnings=fetch_warnings,
            audit_trail=[],
            special_handling_notes=spec_notes[:15],
            evidence_links=evidence,
        )

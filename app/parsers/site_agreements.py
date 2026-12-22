"""Parsers for flentitlements.aspx and fldrill.aspx."""
from __future__ import annotations

import re

from app.auth.ntlm_client import build_report_url
from app.models import SiteAgreement
from app.parsers.html_utils import HtmlCell, extract_by_id, parse_tables

FL_RE = re.compile(r"^\d{6,12}$")


def normalize_fl_number(raw: str) -> str:
    cleaned = re.sub(r"\s+", "", raw or "")
    if not FL_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid Site FL number format: {raw!r} (expected 6-12 digits, e.g. 0001234567)")
    return cleaned


def parse_fl_drilldown(page_html: str, site_fl: str, url: str) -> dict[str, str]:
    """Parse fldrill.aspx?site_id=<FL> summary header table."""
    info: dict[str, str] = {
        "site_fl": site_fl,
        "url": url,
        "account_name": "",
        "parent_id": "",
        "parent_name": "",
        "site_address": "",
        "site_country": "",
        "region": "",
        "credit_risk": "N",
        "site_status": "",
        "customer_alias": "",
        "customer_alias_tier": "",
    }
    addr_lines: list[str] = []
    for tb in parse_tables(page_html):
        if not tb.rows:
            continue
        first_row = [c.text for c in tb.rows[0]]
        if site_fl not in first_row and not any("Siebel Parent:" in cell for cell in first_row):
            continue
        for row_idx, row in enumerate(tb.rows):
            texts = [c.text for c in row]
            if row_idx == 0 and len(texts) >= 2:
                info["account_name"] = texts[1]
            elif 1 <= row_idx <= 5 and len(texts) >= 2 and not texts[0] and texts[1]:
                addr_lines.append(texts[1])
            for i, cell in enumerate(texts):
                low = cell.rstrip(":").strip().lower()
                nxt = texts[i + 1] if i + 1 < len(texts) else ""
                nxt2 = texts[i + 2] if i + 2 < len(texts) else ""
                if low == "siebel parent":
                    info["parent_id"] = nxt
                    info["parent_name"] = nxt2
                elif low == "region":
                    info["region"] = nxt
                elif low == "credit risk":
                    info["credit_risk"] = nxt or "N"
                elif low == "status" and not info["site_status"]:
                    info["site_status"] = nxt
                elif low == "customer alias":
                    info["customer_alias"] = nxt
                elif low == "customer alias tier":
                    info["customer_alias_tier"] = nxt
        break

    if not info["customer_alias_tier"]:
        info["customer_alias_tier"] = extract_by_id(page_html, "lblCustomerAliasTier")
    if addr_lines:
        info["site_country"] = addr_lines[-1]
        info["site_address"] = ", ".join(addr_lines)
    return info


def _cell(row: list[HtmlCell], idx: dict[str, int], name: str) -> str:
    pos = idx.get(name)
    if pos is None or pos >= len(row):
        return ""
    return row[pos].text


def _cell_href(row: list[HtmlCell], idx: dict[str, int], name: str) -> str:
    pos = idx.get(name)
    if pos is None or pos >= len(row) or not row[pos].hrefs:
        return ""
    try:
        return build_report_url(row[pos].hrefs[0])
    except ValueError:
        return ""


def parse_site_agreements(page_html: str) -> list[SiteAgreement]:
    tables = parse_tables(page_html)
    results: list[SiteAgreement] = []

    for tb in tables:
        header_idx: dict[str, int] | None = None
        start_row = 0
        for i, row in enumerate(tb.rows[:4]):
            names = [c.text for c in row]
            if "Agree Num" in names and "Agree Status" in names:
                header_idx = {name: pos for pos, name in enumerate(names) if name}
                start_row = i + 1
                break
        if not header_idx:
            continue

        for row in tb.rows[start_row:]:
            agree_num = _cell(row, header_idx, "Agree Num")
            if not agree_num:
                continue
            site = _cell(row, header_idx, "Site")
            ent_type = _cell(row, header_idx, "Entitlement Type")
            agree_url = _cell_href(row, header_idx, "Agree Num")
            if not agree_url and site and agree_num:
                agree_url = build_report_url(
                    f"assetagree.aspx?fl={site}&agree_num={agree_num}&ent_type={ent_type or 'LOOKUP'}"
                )

            results.append(
                SiteAgreement(
                    site=site,
                    account=_cell(row, header_idx, "Account"),
                    agree_num=agree_num,
                    agree_url=agree_url,
                    agree_name=_cell(row, header_idx, "Agree Name"),
                    contract_num=_cell(row, header_idx, "Contract Num"),
                    contract_line_num=_cell(row, header_idx, "Contract Line Num"),
                    subscription_id=_cell(row, header_idx, "Subscription ID"),
                    agree_status=_cell(row, header_idx, "Agree Status"),
                    start_date=_cell(row, header_idx, "Agree Start Date"),
                    end_date=_cell(row, header_idx, "Agree End Date"),
                    cancel_date=_cell(row, header_idx, "Agree Cancel Date"),
                    agree_code=_cell(row, header_idx, "Agree Code"),
                    svc_mat_code=_cell(row, header_idx, "Svc Mat Code"),
                    svc_mat_desc=_cell(row, header_idx, "Svc Mat Desc"),
                    entitlement_type=ent_type,
                    service_hours=_cell(row, header_idx, "Service Hours"),
                    co_delivery=_cell(row, header_idx, "Co-Delivery Indicator"),
                    fulfilled_by_id=_cell(row, header_idx, "Entitlement Fulfilled By"),
                    fulfilled_by_name=_cell(row, header_idx, "Entitlement Fulfilled By Name"),
                )
            )
    return results

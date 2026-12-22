"""Parsers for fourpointentitlementvalidation.aspx, audittrail.aspx, and flspechand.aspx."""
from __future__ import annotations

import re

from app.auth.ntlm_client import build_report_url
from app.models import AuditTrailEntry, FourPointStep
from app.parsers.html_utils import HtmlCell, parse_tables


def _cell(row: list[HtmlCell], idx: dict[str, int], name: str) -> str:
    pos = idx.get(name)
    if pos is None or pos >= len(row):
        return ""
    return row[pos].text


def _row_links(row: list[HtmlCell]) -> list[str]:
    out: list[str] = []
    for cell in row:
        for href in cell.hrefs:
            try:
                norm = build_report_url(href)
            except ValueError:
                continue
            if norm not in out:
                out.append(norm)
    return out


def parse_four_point_validation(page_html: str) -> dict:
    """Parse 4 Point Entitlement Validation table (Steps 0-20) including drill-down links.

    Per avaya-contract-lookup rules: Step 0 (`SR Is Entitled?`) is the primary
    gate; if Step 0 = Y, downstream Duplicate Site `N` rows must NOT be treated
    as billing conclusions. When Step 0 = N, extract alternate entitled asset IDs
    (from Steps 2/4/8) and Duplicate Site coverage hits (Steps 10-19).
    """
    steps: list[FourPointStep] = []
    for tb in parse_tables(page_html):
        hdr: dict[str, int] | None = None
        start = 0
        for i, row in enumerate(tb.rows[:4]):
            names = [c.text for c in row]
            if "Step" in names and "Y/N" in names:
                hdr = {name: pos for pos, name in enumerate(names) if name}
                start = i + 1
                break
        if not hdr:
            continue
        for row in tb.rows[start:]:
            step_num = _cell(row, hdr, "Step")
            if not step_num.isdigit():
                continue
            steps.append(
                FourPointStep(
                    step=step_num,
                    description=_cell(row, hdr, "Validation Description"),
                    result=_cell(row, hdr, "Y/N"),
                    explanation=_cell(row, hdr, "Recommendation/Report Explanation"),
                    links=_row_links(row),
                )
            )
        if steps:
            break

    steps_map = {s.step: s.result.upper() for s in steps if s.result}
    step0 = next((s for s in steps if s.step == "0"), None)
    step0_is_y = bool(step0 and step0.result.upper() == "Y")

    # Extract alternate entitled asset IDs linked by Steps 2, 3, 4, 5, 8
    alternate_asset_ids: list[str] = []
    duplicate_site_links: list[str] = []
    for s in steps:
        if s.step in ("2", "3", "4", "5", "8") and s.result.upper() == "Y":
            for lnk in s.links:
                m = re.search(r"[?&]asset=([^&]+)", lnk, re.I)
                if m and m.group(1) not in alternate_asset_ids:
                    alternate_asset_ids.append(m.group(1))
        if s.step in ("10", "13", "14", "15", "16", "17") and s.result.upper() == "Y":
            for lnk in s.links:
                if lnk not in duplicate_site_links:
                    duplicate_site_links.append(lnk)

    duplicate_site_found = (not step0_is_y) and steps_map.get("10") == "Y"
    duplicate_site_has_coverage = duplicate_site_found and any(
        steps_map.get(st) == "Y" for st in ("13", "14", "16", "17", "19")
    )

    # Filter displayed steps cleanly
    relevant_steps = []
    for s in steps:
        if s.step == "0":
            relevant_steps.append(s)
        elif step0_is_y:
            if s.step == "20" and s.result.upper() == "Y":
                relevant_steps.append(s)
        else:
            if s.result or s.explanation:
                relevant_steps.append(s)

    return {
        "available": bool(steps),
        "step0_entitled": step0.result if step0 else "",
        "step0_explanation": step0.explanation if step0 else "",
        "steps_map": steps_map,
        "alternate_asset_ids": alternate_asset_ids,
        "duplicate_site_found": duplicate_site_found,
        "duplicate_site_has_coverage": duplicate_site_has_coverage,
        "duplicate_site_links": duplicate_site_links,
        "outside_service_hours": (not step0_is_y) and steps_map.get("3") == "Y",
        "service_type_mismatch": (not step0_is_y) and steps_map.get("2") == "Y" and steps_map.get("4") == "N",
        "expired_lt_60d": (not step0_is_y) and (steps_map.get("5") == "Y" or steps_map.get("16") == "Y"),
        "pending_lt_30d": (not step0_is_y) and (steps_map.get("6") == "Y" or steps_map.get("17") == "Y"),
        "steps": [
            {
                "step": s.step,
                "description": s.description,
                "result": s.result,
                "explanation": s.explanation,
                "links": s.links,
            }
            for s in relevant_steps
        ],
    }


ENTITLEMENT_AUDIT_OBJECTS = {
    "BILLABLE_FLG",
    "ENTITLE_FLG",
    "OVERRIDE_FLG",
    "AGREE_ID",
    "ENTL_ID",
    "ASSET_ID",
    "X_BILLABLE_REASON",
    "X_OVERRIDE_REASON",
    "X_PARTS_ENTITLED",
    "ENTITLEMENT NAME",
}


def parse_audit_trail(page_html: str) -> list[AuditTrailEntry]:
    """Parse audittrail.aspx focusing ONLY on parent SR billing/entitlement changes."""
    entries: list[AuditTrailEntry] = []
    for tb in parse_tables(page_html):
        hdr: dict[str, int] | None = None
        start = 0
        for i, row in enumerate(tb.rows[:4]):
            names = [c.text for c in row]
            if "TYPE" in names and "OBJECT_NAME" in names:
                hdr = {name: pos for pos, name in enumerate(names) if name}
                start = i + 1
                break
        if not hdr:
            continue
        for row in tb.rows[start:]:
            rec_type = _cell(row, hdr, "TYPE").upper()
            obj_name = _cell(row, hdr, "OBJECT_NAME").upper()
            if rec_type == "ACTIVITY":
                continue
            if obj_name not in ENTITLEMENT_AUDIT_OBJECTS and not any(
                kw in obj_name for kw in ("BILL", "ENTITL", "AGREE", "OVERRID")
            ):
                continue
            entries.append(
                AuditTrailEntry(
                    record_type=rec_type,
                    table_rec_id=_cell(row, hdr, "TABLE_REC_ID"),
                    object_name=obj_name,
                    old_value=_cell(row, hdr, "OLD_VALUE"),
                    new_value=_cell(row, hdr, "NEW_VALUE"),
                    action=_cell(row, hdr, "RECORD_TYPE"),
                    audit_src=_cell(row, hdr, "AUDIT_SRC"),
                    created=_cell(row, hdr, "CREATED"),
                    user_login=_cell(row, hdr, "USER_LOGIN"),
                )
            )
    return entries


def parse_special_handling_notes(page_html: str) -> list[dict[str, str]]:
    """Parse flspechand.aspx (Special Handling Notes)."""
    notes: list[dict[str, str]] = []
    for tb in parse_tables(page_html):
        hdr: dict[str, int] | None = None
        start = 0
        for i, row in enumerate(tb.rows[:4]):
            names = [c.text for c in row]
            if "Subject" in names and "Note" in names:
                hdr = {name: pos for pos, name in enumerate(names) if name}
                start = i + 1
                break
        if not hdr:
            continue
        for row in tb.rows[start:]:
            subj = _cell(row, hdr, "Subject")
            note = _cell(row, hdr, "Note")
            if not (subj or note):
                continue
            notes.append(
                {
                    "type": _cell(row, hdr, "Type"),
                    "critical": _cell(row, hdr, "Critical"),
                    "subject": subj,
                    "note": note,
                    "expiration_date": _cell(row, hdr, "Expiration Date"),
                    "created": _cell(row, hdr, "Created"),
                }
            )
    return notes

"""Parsers for Co-Delivery lookup pages (LookupTool.aspx?fl4=... and contactcertbp.aspx)."""
from __future__ import annotations

from app.parsers.html_utils import HtmlCell, parse_tables


def _cell(row: list[HtmlCell], idx: dict[str, int], name: str) -> str:
    pos = idx.get(name)
    if pos is None or pos >= len(row):
        return ""
    return row[pos].text


def parse_codelivery_lookup(page_html: str) -> list[dict[str, str]]:
    """Parse LookupTool.aspx?fl4=<FL> (Co Delivery Contracts for an FL)."""
    rows_out: list[dict[str, str]] = []
    for tb in parse_tables(page_html):
        hdr: dict[str, int] | None = None
        start = 0
        for i, row in enumerate(tb.rows[:4]):
            names = [c.text for c in row]
            if "Entitlement Fulfilled By Name" in names and "Agreement #" in names:
                hdr = {name: pos for pos, name in enumerate(names) if name}
                start = i + 1
                break
        if not hdr:
            continue
        for row in tb.rows[start:]:
            agree_num = _cell(row, hdr, "Agreement #")
            if not agree_num:
                continue
            rows_out.append(
                {
                    "agree_num": agree_num,
                    "co_delivery_flag": _cell(row, hdr, "Co Delivery Flag"),
                    "fulfilled_by": _cell(row, hdr, "Entitlement Fulfilled By"),
                    "fulfilled_by_name": _cell(row, hdr, "Entitlement Fulfilled By Name"),
                    "status": _cell(row, hdr, "Agreement Status"),
                    "start_date": _cell(row, hdr, "Agreement Start Date"),
                    "end_date": _cell(row, hdr, "Agreement End Date"),
                    "svc_mat_desc": _cell(row, hdr, "Svc Mat Desc"),
                }
            )
    return rows_out


def parse_certified_contacts_bp(page_html: str) -> list[dict[str, str]]:
    """Parse contactcertbp.aspx (certified contacts under Business Partner)."""
    contacts: list[dict[str, str]] = []
    for tb in parse_tables(page_html):
        hdr: dict[str, int] | None = None
        start = 0
        for i, row in enumerate(tb.rows[:4]):
            names = [c.text for c in row]
            if any("contact" in n.lower() or "email" in n.lower() or "name" in n.lower() for n in names) and len(names) >= 2:
                if "Step" in names:
                    continue
                hdr = {name: pos for pos, name in enumerate(names) if name}
                start = i + 1
                break
        if not hdr:
            continue
        for row in tb.rows[start:]:
            vals = {k: _cell(row, hdr, k) for k in hdr}
            if any(vals.values()):
                contacts.append(vals)
        if contacts:
            break
    return contacts

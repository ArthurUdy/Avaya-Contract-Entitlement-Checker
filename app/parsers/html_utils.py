"""Reusable stdlib HTML parsing helpers shared by all report.avaya.com page parsers."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from html.parser import HTMLParser


def clean_text(raw: str) -> str:
    txt = html.unescape(raw or "").replace("\xa0", " ")
    return re.sub(r"\s+", " ", txt).strip()


def strip_tags(raw_html: str) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", raw_html or "")
    return clean_text(no_tags)


def extract_by_id(page_html: str, element_id: str) -> str:
    pattern = rf'<(?:span|a|label|td|div)[^>]*\bid=["\']{re.escape(element_id)}["\'][^>]*>(.*?)</(?:span|a|label|td|div)>'
    m = re.search(pattern, page_html, re.I | re.S)
    return strip_tags(m.group(1)) if m else ""


def extract_href_inside_id(page_html: str, element_id: str) -> str:
    pattern = rf'<(?:span|td|div)[^>]*\bid=["\']{re.escape(element_id)}["\'][^>]*>(.*?)</(?:span|td|div)>'
    m = re.search(pattern, page_html, re.I | re.S)
    if not m:
        return ""
    m_href = re.search(r'href=["\']([^"\']+)["\']', m.group(1), re.I)
    return html.unescape(m_href.group(1)).strip() if m_href else ""


@dataclass
class HtmlCell:
    text: str
    hrefs: list[str] = field(default_factory=list)


@dataclass
class HtmlTable:
    table_id: str
    rows: list[list[HtmlCell]] = field(default_factory=list)


class TableParser(HTMLParser):
    """Lightweight HTML table extractor preserving cell text and anchor hrefs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[HtmlTable] = []
        self._stack: list[dict] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style"):
            self._skip += 1
            return
        if self._skip:
            return
        attr = {k.lower(): (v or "") for k, v in attrs}
        if t == "table":
            self._stack.append({
                "id": attr.get("id", ""),
                "rows": [],
                "row": None,
                "cell_text": None,
                "cell_hrefs": None,
            })
            return
        if not self._stack:
            return
        cur = self._stack[-1]
        if t == "tr":
            cur["row"] = []
        elif t in ("td", "th") and cur["row"] is not None:
            cur["cell_text"] = []
            cur["cell_hrefs"] = []
        elif t == "a" and cur["cell_hrefs"] is not None and attr.get("href"):
            cur["cell_hrefs"].append(html.unescape(attr["href"]).strip())
        elif t == "br" and cur["cell_text"] is not None:
            cur["cell_text"].append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style") and self._skip:
            self._skip -= 1
            return
        if self._skip or not self._stack:
            return
        cur = self._stack[-1]
        if t in ("td", "th") and cur["cell_text"] is not None and cur["row"] is not None:
            text = clean_text("".join(cur["cell_text"]))
            cur["row"].append(HtmlCell(text=text, hrefs=cur["cell_hrefs"] or []))
            cur["cell_text"] = None
            cur["cell_hrefs"] = None
        elif t == "tr" and cur["row"] is not None:
            if any(c.text or c.hrefs for c in cur["row"]):
                cur["rows"].append(cur["row"])
            cur["row"] = None
        elif t == "table":
            done = self._stack.pop()
            self.tables.append(HtmlTable(table_id=done["id"], rows=done["rows"]))

    def handle_data(self, data: str) -> None:
        if self._skip or not self._stack:
            return
        cur = self._stack[-1]
        if cur["cell_text"] is not None:
            cur["cell_text"].append(data)


def parse_tables(page_html: str) -> list[HtmlTable]:
    p = TableParser()
    p.feed(page_html or "")
    return p.tables


def parse_report_date(value: str) -> date | None:
    """Parse common Siebel/Report date strings into a date object.

    Handles:
    - YYYY-MM-DD (flentitlements.aspx, assetagree.aspx)
    - M/D/YYYY H:MM:SS AM/PM (casedetails.aspx, assetdetails.aspx)
    - M/D/YYYY
    - DD-Mon-YY / DD-Mon-YYYY
    """
    s = clean_text(value)
    if not s:
        return None
    # Strip trailing time portion if ISO date starts with YYYY-MM-DD
    m_iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            return None
    for fmt in (
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y",
        "%d-%b-%y",
        "%d-%b-%Y",
    ):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None

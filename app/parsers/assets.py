"""Parsers for flassets.aspx, flproductassets.aspx, assetagree.aspx, and assetdetails.aspx."""
from __future__ import annotations

from app.auth.ntlm_client import build_report_url
from app.models import (
    AgreementAssetRow,
    AssetEntitlement,
    AssetSummary,
    ProductFamilyBucket,
)
from app.parsers.html_utils import HtmlCell, parse_tables


def _cell(row: list[HtmlCell], idx: dict[str, int], name: str) -> str:
    pos = idx.get(name)
    if pos is None or pos >= len(row):
        return ""
    return row[pos].text


def parse_fl_assets_summary(page_html: str) -> list[ProductFamilyBucket]:
    """Parse flassets.aspx (Assets by Product grouped by LOB / Group / Family)."""
    buckets: list[ProductFamilyBucket] = []
    for tb in parse_tables(page_html):
        hdr: dict[str, int] | None = None
        start = 0
        for i, row in enumerate(tb.rows[:4]):
            names = [c.text for c in row]
            if "Product LOB" in names and "Product Family" in names:
                hdr = {name: pos for pos, name in enumerate(names) if name}
                start = i + 1
                break
        if not hdr:
            continue
        for row in tb.rows[start:]:
            lob = _cell(row, hdr, "Product LOB")
            group = _cell(row, hdr, "Product Group")
            fam = _cell(row, hdr, "Product Family")
            if not (lob or group or fam):
                continue
            assets_pos = hdr.get("Assets")
            url = ""
            if assets_pos is not None and assets_pos < len(row) and row[assets_pos].hrefs:
                try:
                    url = build_report_url(row[assets_pos].hrefs[0])
                except ValueError:
                    url = ""
            try:
                asset_count = int(_cell(row, hdr, "Assets").replace(",", "") or "0")
            except ValueError:
                asset_count = 0
            try:
                qty = int(_cell(row, hdr, "Qty").replace(",", "") or "0")
            except ValueError:
                qty = 0
            buckets.append(
                ProductFamilyBucket(
                    product_lob=lob,
                    product_group=group,
                    product_family=fam,
                    asset_count=asset_count,
                    qty=qty,
                    url=url,
                )
            )
    return buckets


def parse_fl_product_assets(page_html: str) -> list[AssetSummary]:
    """Parse flproductassets.aspx (assets belonging to a product family at a site)."""
    assets: list[AssetSummary] = []
    for tb in parse_tables(page_html):
        hdr: dict[str, int] | None = None
        start = 0
        for i, row in enumerate(tb.rows[:4]):
            names = [c.text for c in row]
            if "Asset Num" in names and "Product" in names:
                hdr = {name: pos for pos, name in enumerate(names) if name}
                start = i + 1
                break
        if not hdr:
            continue
        for row in tb.rows[start:]:
            asset_num = _cell(row, hdr, "Asset Num")
            if not asset_num:
                continue
            pos = hdr["Asset Num"]
            url = ""
            if pos < len(row) and row[pos].hrefs:
                try:
                    url = build_report_url(row[pos].hrefs[0])
                except ValueError:
                    url = ""
            if not url:
                url = build_report_url(f"assetdetails.aspx?asset={asset_num}")
            assets.append(
                AssetSummary(
                    asset_num=asset_num,
                    url=url,
                    product_desc=_cell(row, hdr, "Product"),
                    product_id=_cell(row, hdr, "Product ID"),
                    se_code=_cell(row, hdr, "SE Code"),
                    seid=_cell(row, hdr, "SE ID"),
                    asset_entitled=_cell(row, hdr, "Asset Entitled"),
                    site_entitled=_cell(row, hdr, "Site Entitled"),
                )
            )
    return assets


def parse_agreement_assets(page_html: str) -> list[AgreementAssetRow]:
    """Parse assetagree.aspx (Assets Under Agreement)."""
    rows_out: list[AgreementAssetRow] = []
    for tb in parse_tables(page_html):
        hdr: dict[str, int] | None = None
        start = 0
        for i, row in enumerate(tb.rows[:4]):
            names = [c.text for c in row]
            if "Agree Num" in names and "Asset Num" in names:
                hdr = {name: pos for pos, name in enumerate(names) if name}
                start = i + 1
                break
        if not hdr:
            continue
        for row in tb.rows[start:]:
            asset_num = _cell(row, hdr, "Asset Num")
            if not asset_num:
                continue
            rows_out.append(
                AgreementAssetRow(
                    agree_num=_cell(row, hdr, "Agree Num"),
                    agree_name=_cell(row, hdr, "Agree Name"),
                    agree_status=_cell(row, hdr, "Agree Status"),
                    agree_start_date=_cell(row, hdr, "Agree Start Date"),
                    agree_end_date=_cell(row, hdr, "Agree End Date"),
                    asset_num=asset_num,
                    quantity=_cell(row, hdr, "Quantity"),
                    material_code=_cell(row, hdr, "Material Code"),
                    material_desc=_cell(row, hdr, "Material Desc"),
                    se_code=_cell(row, hdr, "SE Code"),
                    seid=_cell(row, hdr, "SE ID"),
                )
            )
    return rows_out


def parse_asset_details(page_html: str, asset_num: str, url: str) -> AssetSummary:
    """Parse assetdetails.aspx (tDetails + tEntitlements)."""
    tables = parse_tables(page_html)
    kv: dict[str, str] = {}
    entitlements: list[AssetEntitlement] = []

    for tb in tables:
        if tb.table_id == "tDetails":
            for row in tb.rows:
                # Rows often have 2 pairs: [label1, val1, label2, val2]
                i = 0
                while i + 1 < len(row):
                    k = row[i].text.rstrip(":").strip()
                    v = row[i + 1].text.strip()
                    if k:
                        kv[k] = v
                    i += 2
        elif tb.table_id == "tEntitlements":
            hdr: dict[str, int] | None = None
            start = 0
            for idx_row, row in enumerate(tb.rows[:4]):
                names = [c.text for c in row]
                if "Entlmnt Name" in names and "Status" in names:
                    hdr = {name: pos for pos, name in enumerate(names) if name}
                    start = idx_row + 1
                    break
            if hdr:
                for row in tb.rows[start:]:
                    ent_name = _cell(row, hdr, "Entlmnt Name")
                    if not ent_name:
                        continue
                    entitlements.append(
                        AssetEntitlement(
                            entitlement_name=ent_name,
                            agreement_name=_cell(row, hdr, "Agrmnt Name"),
                            start_date=_cell(row, hdr, "Start Date"),
                            end_date=_cell(row, hdr, "End Date"),
                            status=_cell(row, hdr, "Status"),
                            service_hours=_cell(row, hdr, "Service Hrs"),
                            entitlement_type=_cell(row, hdr, "Type"),
                            metrics=_cell(row, hdr, "Metrics"),
                        )
                    )

    return AssetSummary(
        asset_num=kv.get("Asset Number", asset_num) or asset_num,
        url=url,
        product_desc=kv.get("Product Desc", ""),
        product_id=kv.get("Product ID", ""),
        operational_skill=kv.get("Operational Skill", ""),
        lob=kv.get("LOB", ""),
        product_group=kv.get("Product Group", ""),
        product_family=kv.get("Product Family", ""),
        se_code=kv.get("SE Code", ""),
        seid=kv.get("SEID", ""),
        asset_status=kv.get("Asset Status", ""),
        asset_entitled=kv.get("Asset Entitlements", ""),
        site_entitled=kv.get("Site Entitlements", ""),
        sales_status=kv.get("Sales Status", ""),
        end_of_sale_date=kv.get("End of Sale Date", ""),
        eoms_sw_date=kv.get("End of Manufacturer Support (No Tier 4 Support) for Software", ""),
        eoms_hw_date=kv.get("End of Manufacturer Support (No Tier 4 Support) for Hardware", ""),
        targeted_eoss_date=kv.get("Targeted End of Services Support", ""),
        actual_eoss_date=kv.get("Actual End of Services Support", ""),
        entitlements=entitlements,
    )

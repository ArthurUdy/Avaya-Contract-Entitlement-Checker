"""Parser for report.avaya.com/siebelreports/casedetails.aspx."""
from __future__ import annotations

import html
import re

from app.auth.ntlm_client import build_report_url
from app.models import SRDetails
from app.parsers.html_utils import extract_by_id, extract_href_inside_id

CASE_ID_RE = re.compile(r"^1-\d+$")


def normalize_sr_number(raw: str) -> str:
    cleaned = (raw or "").strip().upper()
    if not CASE_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid SR number format: {raw!r} (expected e.g. 1-12345678901)")
    return cleaned


def parse_case_details(page_html: str, sr_number: str, url: str) -> SRDetails:
    parsed_sr = extract_by_id(page_html, "lSRNumber1")
    if not parsed_sr:
        raise ValueError(f"SR {sr_number} was not found or page did not contain Siebel SR Details.")

    # Extract Site FL code cleanly from flentitlements/fldrill links or lFLCode prefix
    site_fl = ""
    m_fl = re.search(r"flentitlements\.aspx\?fl=(\d+)", page_html, re.I)
    if m_fl:
        site_fl = m_fl.group(1)
    else:
        raw_fl = extract_by_id(page_html, "lFLCode")
        m_num = re.search(r"\b(\d{6,12})\b", raw_fl)
        if m_num:
            site_fl = m_num.group(1)

    # Asset link
    asset_num = ""
    asset_url = ""
    m_asset = re.search(r'href=["\']([^"\']*assetdetails\.aspx\?asset=([^"\'&<>]+))["\']', page_html, re.I)
    if m_asset:
        asset_url = build_report_url(html.unescape(m_asset.group(1)))
        asset_num = html.unescape(m_asset.group(2)).strip()

    # Agreement link
    agree_num = extract_by_id(page_html, "lAgreeNum")
    agree_url = ""
    m_agree = re.search(r'href=["\']([^"\']*assetagree\.aspx\?[^"\'<>]+)["\']', page_html, re.I)
    if m_agree:
        agree_url = build_report_url(html.unescape(m_agree.group(1)))
    elif site_fl and agree_num:
        agree_url = build_report_url(f"assetagree.aspx?fl={site_fl}&agree_num={agree_num}&ent_type=LOOKUP")

    # Certified contacts link (Co-Delivery)
    cert_url = ""
    cert_href = extract_href_inside_id(page_html, "lReportedByHasCert")
    if not cert_href:
        m_cert = re.search(r'href=["\']([^"\']*contactcertbp\.aspx\?[^"\'<>]+)["\']', page_html, re.I)
        if m_cert:
            cert_href = html.unescape(m_cert.group(1))
    if cert_href:
        try:
            cert_url = build_report_url(cert_href)
        except ValueError:
            cert_url = ""

    # Site address concatenation
    addr_parts = [
        extract_by_id(page_html, "lFLAddress"),
        extract_by_id(page_html, "lFLCityStateZip"),
        extract_by_id(page_html, "lFLCountry"),
    ]
    site_address = ", ".join(p for p in addr_parts if p)

    desc = extract_by_id(page_html, "lCASEDESCRIPTION")
    if len(desc) > 400:
        desc = desc[:397] + "..."

    return SRDetails(
        sr_number=parsed_sr,
        url=url,
        account_name=extract_by_id(page_html, "lSiteName"),
        site_fl=site_fl,
        site_address=site_address,
        site_country=extract_by_id(page_html, "lFLCountry"),
        customer_alias_tier=extract_by_id(page_html, "lCustomerAliasTier"),
        parent_id=extract_by_id(page_html, "lParentId"),
        parent_name=extract_by_id(page_html, "lParentName"),
        current_site_time=extract_by_id(page_html, "lCustomerTime"),
        utc_offset=extract_by_id(page_html, "lTimeOffset"),
        timezone=extract_by_id(page_html, "lTimeZone"),
        date_created=extract_by_id(page_html, "lDateCreated"),
        product=extract_by_id(page_html, "lProduct"),
        operational_skill=extract_by_id(page_html, "lOpSkill"),
        asset_number=asset_num,
        asset_url=asset_url,
        se_code=extract_by_id(page_html, "lSECode"),
        seid=extract_by_id(page_html, "lSEID"),
        asset_subscription=extract_by_id(page_html, "lAssetSubscription"),
        agreement_number=agree_num,
        agreement_url=agree_url,
        agreement_name=extract_by_id(page_html, "lAgreeName"),
        agreement_code=extract_by_id(page_html, "lAgreeCode"),
        agreement_status=extract_by_id(page_html, "lAgreeStatus"),
        entitlement_name=extract_by_id(page_html, "lEntName"),
        entitlement_type=extract_by_id(page_html, "lEntType"),
        entitlement_start_date=extract_by_id(page_html, "lEntStartDate"),
        entitlement_end_date=extract_by_id(page_html, "lEntEndDate"),
        entitlement_status=extract_by_id(page_html, "lEntStatus"),
        service_hours=extract_by_id(page_html, "lSrvHrs"),
        co_delivery=extract_by_id(page_html, "lCoDelivery"),
        billable=extract_by_id(page_html, "lBillable"),
        override=extract_by_id(page_html, "lOverride"),
        credit_risk=extract_by_id(page_html, "lCreditRisk"),
        sr_type=extract_by_id(page_html, "lType"),
        service_action=extract_by_id(page_html, "lSubType"),
        status=extract_by_id(page_html, "lStatus"),
        sub_status=extract_by_id(page_html, "lSubStatus"),
        severity=extract_by_id(page_html, "lSeverity"),
        reported_by_name=extract_by_id(page_html, "lReportedByName"),
        reported_by_email=extract_by_id(page_html, "hlReportedByEmail"),
        reported_by_bp_link_id=extract_by_id(page_html, "lReportedByBpLinkId"),
        reported_by_has_cert=extract_by_id(page_html, "lReportedByHasCert"),
        cert_contacts_url=cert_url,
        in_support_of_site=extract_by_id(page_html, "lInSupportOfSite"),
        in_support_of_name=extract_by_id(page_html, "lInSupportOfName"),
        description_preview=desc,
    )

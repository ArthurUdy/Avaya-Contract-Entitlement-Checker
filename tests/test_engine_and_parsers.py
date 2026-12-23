"""Unit and regression tests for Avaya Contract Checker (parsers, auth, term & scope engine)."""
from __future__ import annotations

import re
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

from app.auth.ntlm_client import FetchResponse, ReportClient, build_report_url, validate_report_url
from app.auth.session_store import SessionStore
from app.config_loader import load_config
from app.engine.orchestrator import ContractCheckOrchestrator
from app.engine.product_matcher import summarize_site_covered_products
from app.engine.scope_evaluator import build_scope_matrix, evaluate_capabilities
from app.engine.term_evaluator import add_calendar_months, evaluate_term
from app.models import AssetEntitlement, AssetSummary, SiteAgreement
from app.parsers.case_details import normalize_sr_number, parse_case_details
from app.parsers.site_agreements import normalize_fl_number, parse_fl_drilldown
from app.parsers.validation_audit import parse_audit_trail, parse_four_point_validation


class TestTermAndGracePeriod(unittest.TestCase):
    def test_calendar_month_clamping(self) -> None:
        self.assertEqual(add_calendar_months(date(2026, 12, 31), 2), date(2027, 2, 28))
        self.assertEqual(add_calendar_months(date(2027, 12, 31), 2), date(2028, 2, 29))
        self.assertEqual(add_calendar_months(date(2026, 11, 2), 2), date(2027, 1, 2))

    def test_grace_period_exact_two_calendar_months(self) -> None:
        ref = date(2026, 12, 22)
        # Exactly 2 calendar months ago -> still inside grace period (0 days remaining)
        t_boundary = evaluate_term("Expired", "2025-10-22", "2026-10-22", reference_date=ref, grace_months=2)
        self.assertEqual(t_boundary.state, "grace_period")
        self.assertEqual(t_boundary.grace_until, date(2026, 12, 22))
        self.assertEqual(t_boundary.grace_days_remaining, 0)

        # 1 day beyond 2 calendar months -> expired
        t_past = evaluate_term("Expired", "2025-10-21", "2026-10-21", reference_date=ref, grace_months=2)
        self.assertEqual(t_past.state, "expired")

    def test_siebel_expired_with_cancel_date_equal_end_date_is_grace_period(self) -> None:
        ref = date(2026, 12, 22)
        # Real Siebel pattern: Cancel Date populated equal to End Date on normally expired rows
        t = evaluate_term(
            "Expired",
            "2025-12-01",
            "2026-11-02",
            cancel_date_str="2026-11-02",
            reference_date=ref,
            grace_months=2,
        )
        self.assertEqual(t.state, "grace_period")
        self.assertEqual(t.days_expired, 50)
        self.assertEqual(t.grace_until, date(2027, 1, 2))

    def test_cancelled_contract_is_not_grace_period(self) -> None:
        ref = date(2026, 12, 22)
        t = evaluate_term("Cancelled", "2025-01-01", "2026-12-01", cancel_date_str="2026-11-15", reference_date=ref)
        self.assertEqual(t.state, "cancelled")

    def test_pending_within_30_days(self) -> None:
        ref = date(2026, 12, 22)
        t = evaluate_term("Pending", "2027-01-10", "2028-01-10", reference_date=ref)
        self.assertEqual(t.state, "pending_soon")


class TestSecurityAndAuth(unittest.TestCase):
    def test_url_allowlist_and_https_upgrade(self) -> None:
        self.assertEqual(
            build_report_url("http://report.avaya.com/siebelreports/contactcertbp.aspx?sr_num=1-1"),
            "https://report.avaya.com/siebelreports/contactcertbp.aspx?sr_num=1-1",
        )
        with self.assertRaises(ValueError):
            validate_report_url("https://evil.example.com/siebelreports/casedetails.aspx")
        with self.assertRaises(ValueError):
            validate_report_url("http://report.avaya.com/siebelreports/casedetails.aspx")
        with self.assertRaises(ValueError):
            validate_report_url("https://report.avaya.com/admin/secret.aspx")

    def test_session_store_wipes_secrets_on_logout(self) -> None:
        store = SessionStore(idle_ttl_seconds=600)
        client = ReportClient("JDOE1", "super-secret")
        sess = store.create("JDOE1", "JANE DOE", client)
        self.assertIsNotNone(store.get(sess.token))
        store.delete(sess.token)
        self.assertIsNone(store.get(sess.token))
        self.assertEqual(client._password, "")

    def test_sr_number_validation(self) -> None:
        self.assertEqual(normalize_sr_number(" 1-12345678901 "), "1-12345678901")
        with self.assertRaises(ValueError):
            normalize_sr_number("1-abc; rm -rf /")

    def test_verify_login_extracts_full_name_from_hlname(self) -> None:
        client = ReportClient("JDOE1", "pw")
        client.get = MagicMock(
            return_value=FetchResponse(
                "https://report.avaya.com/siebelreports/employeedrill.aspx?UserHandle=JDOE1",
                "https://report.avaya.com/siebelreports/employeedrill.aspx?UserHandle=JDOE1",
                200,
                '<tr><td>Name:</td><td><a id="hlName" href="#">JANE DOE</a></td></tr>',
            )
        )
        info = client.verify_login()
        self.assertEqual(info["handle"], "JDOE1")
        self.assertEqual(info["display_name"], "JANE DOE")


class TestParsersAndCapabilities(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()

    def test_audit_trail_excludes_child_activities(self) -> None:
        sample = """
        <table>
          <tr><th>TYPE</th><th>TABLE_REC_ID</th><th>OBJECT_NAME</th><th>OLD_VALUE</th><th>NEW_VALUE</th><th>RECORD_TYPE</th><th>AUDIT_SRC</th><th>CREATED</th><th>USER_LOGIN</th></tr>
          <tr><td>ACTIVITY</td><td>1-AZ123</td><td>BILLABLE_FLG</td><td>N</td><td>Y</td><td>Modify</td><td>User</td><td>12/22/2026</td><td>JDOE1</td></tr>
          <tr><td>SERVICE REQUEST</td><td>1-999</td><td>BILLABLE_FLG</td><td>N</td><td>Y</td><td>Modify</td><td>User</td><td>12/22/2026</td><td>ADMIN1</td></tr>
        </table>
        """
        rows = parse_audit_trail(sample)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].record_type, "SERVICE REQUEST")
        self.assertEqual(rows[0].object_name, "BILLABLE_FLG")

    def test_four_point_step0_y_ignores_duplicate_site_n(self) -> None:
        sample = """
        <table>
          <tr><th>Step</th><th>Validation Description</th><th>Y/N</th><th>Recommendation/Report Explanation</th></tr>
          <tr><td>0</td><td>SR Is Entitled?</td><td>Y</td><td>SR Entitled, no further entitlement validations are required.</td></tr>
          <tr><td>15</td><td>Entitlement found that matches Service Action?</td><td>N</td><td>The request is out of scope and should be billable.</td></tr>
        </table>
        """
        fp = parse_four_point_validation(sample)
        self.assertEqual(fp["step0_entitled"], "Y")
        self.assertEqual([s["step"] for s in fp["steps"]], ["0"])

    def test_no_assets_not_sitewide_is_not_counted_as_covered(self) -> None:
        ag = SiteAgreement(
            site="0001000001", account="Acme", agree_num="1-999-1", agree_url="",
            agree_name="SA PREFERRED+UA", contract_num="0041", contract_line_num="00010",
            subscription_id="", agree_status="Active", start_date="2025-01-01",
            end_date="2028-01-01", cancel_date="", agree_code="PWM", svc_mat_code="123",
            svc_mat_desc="AURA CM LIC", entitlement_type="NO ASSETS NOT SITEWIDE",
            service_hours="24x7", co_delivery="N", fulfilled_by_id="", fulfilled_by_name="",
        )
        caps = evaluate_capabilities([], [ag], self.cfg, reference_date=date(2026, 12, 22))
        self.assertNotIn("break_fix", caps)

    def test_grace_period_applies_to_parts_and_onsite_too(self) -> None:
        asset = AssetSummary(
            asset_num="1-TEST-1",
            url="https://report.avaya.com/siebelreports/assetdetails.aspx?asset=1-TEST-1",
            entitlements=[
                AssetEntitlement(
                    entitlement_name="On-Site Support",
                    agreement_name="SUP ADVANTAGE ON-SITE",
                    start_date="11/3/2025 12:00:00 AM",
                    end_date="11/2/2026 11:59:59 PM",
                    status="Expired",
                    service_hours="8x5",
                    entitlement_type="On- Site Support",
                ),
                AssetEntitlement(
                    entitlement_name="Parts/Media Replacement",
                    agreement_name="SUP ADVANTAGE ON-SITE",
                    start_date="11/3/2025 12:00:00 AM",
                    end_date="11/2/2026 11:59:59 PM",
                    status="Expired",
                    service_hours="8x5",
                    entitlement_type="Parts",
                ),
            ],
        )
        caps = evaluate_capabilities([asset], [], self.cfg, reference_date=date(2026, 12, 22))
        self.assertEqual(caps["onsite_support"]["state"], "grace_period")
        self.assertEqual(caps["parts_replacement"]["state"], "grace_period")
        matrix = build_scope_matrix(caps)
        self.assertEqual(matrix["onsite_support"]["state"], "grace_period")
        self.assertEqual(matrix["parts_replacement"]["state"], "grace_period")


class TestOrchestratorScenarios(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()
        self.orch = ContractCheckOrchestrator(self.cfg)

    def test_grace_period_verdict_on_onsite_request(self) -> None:
        sr_html = """
        <span id="lSRNumber1">1-10000000001</span>
        <span id="lSiteName">Test Bank</span>
        <a href="/siebelreports/flentitlements.aspx?fl=0099999999">Agreements</a>
        <span id="lProduct">G450 MEDIA GATEWAY</span>
        <a href="/siebelreports/assetdetails.aspx?asset=1-ASSET-1">G450</a>
        <span id="lOpSkill">Gateways</span>
        <span id="lAgreeNum">1-AG-1</span>
        <span id="lAgreeName">SUP ADVANTAGE ON-SITE</span>
        <span id="lAgreeStatus">EXPIRED</span>
        <span id="lType">Parts</span>
        <span id="lSubType">Parts/Media Replacement</span>
        <span id="lBillable">N</span>
        <span id="lOverride">N</span>
        <span id="lCoDelivery">N</span>
        <span id="lReportedByHasCert">Not Applicable</span>
        """
        asset_html = """
        <table id="tDetails">
          <tr><td>Asset Number</td><td>1-ASSET-1</td><td>Operational Skill</td><td>Gateways</td></tr>
        </table>
        <table id="tEntitlements">
          <tr><th>Entlmnt Name</th><th>Agrmnt Name</th><th>Start Date</th><th>End Date</th><th>Status</th><th>Service Hrs</th><th>Type</th><th>Metrics</th></tr>
          <tr><td>On-Site Support</td><td>SUP ADVANTAGE ON-SITE</td><td>11/1/2025 12:00:00 AM</td><td>11/5/2026 11:59:59 PM</td><td>Expired</td><td>8x5</td><td>On- Site Support</td><td>N</td></tr>
          <tr><td>Parts/Media Replacement</td><td>SUP ADVANTAGE ON-SITE</td><td>11/1/2025 12:00:00 AM</td><td>11/5/2026 11:59:59 PM</td><td>Expired</td><td>8x5</td><td>Parts</td><td>N</td></tr>
        </table>
        """
        flent_html = """
        <table>
          <tr><td>Agreement Details</td></tr>
          <tr><th>Site</th><th>Account</th><th>Agree Num</th><th>Agree Name</th><th>Contract Num</th><th>Contract Line Num</th><th>Subscription ID</th><th>Agree Status</th><th>Agree Start Date</th><th>Agree End Date</th><th>Agree Cancel Date</th><th>Agree Code</th><th>Svc Mat Code</th><th>Svc Mat Desc</th><th>Entitlement Type</th><th>Service Hours</th><th>Co-Delivery Indicator</th><th>Entitlement Fulfilled By</th><th>Entitlement Fulfilled By Name</th></tr>
          <tr><td>0099999999</td><td>Test Bank</td><td>1-AG-1</td><td>SUP ADVANTAGE ON-SITE</td><td>0041999</td><td>00010</td><td></td><td>Expired</td><td>2025-11-01</td><td>2026-11-05</td><td>2026-11-05</td><td>IPSS</td><td>100</td><td>SA ON-SITE 8X5 CM MED GTWY</td><td>ASSET</td><td>8x5</td><td>N</td><td></td><td></td></tr>
        </table>
        """

        mock_client = MagicMock(spec=ReportClient)

        def fake_get(url: str, **kwargs):
            if "casedetails.aspx" in url:
                return FetchResponse(url, url, 200, sr_html)
            if "assetdetails.aspx" in url:
                return FetchResponse(url, url, 200, asset_html)
            if "flentitlements.aspx" in url:
                return FetchResponse(url, url, 200, flent_html)
            return FetchResponse(url, url, 200, "<html></html>")

        mock_client.get.side_effect = fake_get

        res = self.orch.check_contract(
            mock_client,
            "1-10000000001",
            service_type_id="onsite_support",
            delivery_mode="onsite_and_parts",
            reference_date=date(2026, 12, 22),
        )
        self.assertEqual(res.verdict, "grace_period")
        self.assertEqual(res.can_support, "GRACE_PERIOD")
        self.assertTrue(res.grace_period_active)
        self.assertIn("2027-01-05", res.grace_period_note)
        self.assertEqual(res.best_service_hours, "8x5")
        # Step 6 attaches direct Asset Details link on grace_period verdict
        step6 = next(s for s in res.check_steps if s["step"] == "6")
        self.assertTrue(any("assetdetails.aspx?asset=1-ASSET-1" in l["url"] for l in step6["links"]))
        # Billable=N SR should NOT claim Billable=Y in diagnosis summary
        self.assertEqual(res.billable_diagnosis["sr_billable_flag"], "N")
        self.assertNotIn("Billable=Y", res.billable_diagnosis["summary"])

    def test_4pt_alternate_asset_catches_billable_false_positive(self) -> None:
        sr_html = """
        <span id="lSRNumber1">1-20000000001</span>
        <span id="lSiteName">Example Securities</span>
        <a href="/siebelreports/flentitlements.aspx?fl=0001112223">Agreements</a>
        <span id="lProduct">AES R10 DMCC FULL LIC</span>
        <a href="/siebelreports/assetdetails.aspx?asset=1-BAD-ASSET">AES</a>
        <span id="lOpSkill">AES</span>
        <span id="lType">Break/Fix</span>
        <span id="lSubType">Fault Management</span>
        <span id="lBillable">Y</span>
        <span id="lOverride">N</span>
        <span id="lCoDelivery">N</span>
        <span id="lCreditRisk">N</span>
        <span id="lReportedByHasCert">Not Applicable</span>
        """
        bad_asset_html = '<table id="tDetails"><tr><td>Asset Number</td><td>1-BAD-ASSET</td></tr></table><table id="tEntitlements"></table>'
        good_asset_html = """
        <table id="tDetails">
          <tr><td>Asset Number</td><td>1-GOOD-ASSET</td><td>Operational Skill</td><td>AES</td></tr>
          <tr><td>Actual End of Services Support</td><td>03/11/2025</td><td>Sales Status</td><td>END OF SALE</td></tr>
        </table>
        <table id="tEntitlements">
          <tr><th>Entlmnt Name</th><th>Agrmnt Name</th><th>Start Date</th><th>End Date</th><th>Status</th><th>Service Hrs</th><th>Type</th><th>Metrics</th></tr>
          <tr><td>Fault Management</td><td>SA SW PREFERRED+UA C/D</td><td>3/1/2026 12:00:00 AM</td><td>3/2/2027 11:59:59 PM</td><td>Active</td><td>24x7</td><td>Remote Support</td><td>N</td></tr>
        </table>
        """
        fp_html = """
        <table>
          <tr><th>Step</th><th>Validation Description</th><th>Y/N</th><th>Recommendation/Report Explanation</th></tr>
          <tr><td>0</td><td>SR Is Entitled?</td><td>N</td><td>Not entitled</td></tr>
          <tr><td>1</td><td>SR Has Asset?</td><td>Y</td><td>Has asset</td></tr>
          <tr><td>2</td><td>Active Agreement found for asset within Service Hours?</td><td>Y</td><td><a href="fourpointentitlementvalidationdetails.aspx?step=2&amp;asset=1-GOOD-ASSET&amp;sr_num=1-20000000001">Y</a></td></tr>
          <tr><td>4</td><td>Entitlement found that matches Service Type?</td><td>Y</td><td><a href="assetdetails.aspx?asset=1-GOOD-ASSET">Y</a></td></tr>
        </table>
        """

        mock_client = MagicMock(spec=ReportClient)

        def fake_get(url: str, **kwargs):
            if "casedetails.aspx" in url:
                return FetchResponse(url, url, 200, sr_html)
            if "asset=1-BAD-ASSET" in url:
                return FetchResponse(url, url, 200, bad_asset_html)
            if "asset=1-GOOD-ASSET" in url:
                return FetchResponse(url, url, 200, good_asset_html)
            if "fourpointentitlementvalidation.aspx" in url:
                return FetchResponse(url, url, 200, fp_html)
            return FetchResponse(url, url, 200, "<html></html>")

        mock_client.get.side_effect = fake_get
        res = self.orch.check_contract(mock_client, "1-20000000001", reference_date=date(2026, 12, 22))
        self.assertEqual(res.verdict, "conditional")
        self.assertEqual(res.asset_match_level, "alternate_asset")
        self.assertEqual(res.billable_diagnosis["flag_trustworthiness"], "low_likely_false_positive")
        self.assertTrue(any(c["code"] == "false_positive_wrong_or_missing_asset" for c in res.billable_diagnosis["causes"]))
        self.assertTrue(any("EOSS" in w for w in res.lifecycle_warnings))

    def test_duplicate_site_and_fetch_failure_never_falsely_say_not_covered(self) -> None:
        sr_html = """
        <span id="lSRNumber1">1-30000000001</span>
        <span id="lSiteName">Contoso Media</span>
        <a href="/siebelreports/flentitlements.aspx?fl=0002223334">Agreements</a>
        <span id="lOpSkill">Communication Manager</span>
        <span id="lType">Break/Fix</span>
        <span id="lSubType">Fault Management</span>
        <span id="lBillable">Y</span>
        <span id="lCreditRisk">Y</span>
        <span id="lCoDelivery">N</span>
        <span id="lReportedByHasCert">Not Applicable</span>
        """
        fp_html = """
        <table>
          <tr><th>Step</th><th>Validation Description</th><th>Y/N</th><th>Recommendation/Report Explanation</th></tr>
          <tr><td>0</td><td>SR Is Entitled?</td><td>N</td><td>Not entitled</td></tr>
          <tr><td>10</td><td>Duplicate FL(s) found?</td><td>Y</td><td><a href="fourpointentitlementvalidationdetails.aspx?step=10&amp;sr_num=1-30000000001">Y</a></td></tr>
          <tr><td>13</td><td>Active Agreement found for assets and within Service Hours?</td><td>Y</td><td><a href="fourpointentitlementvalidationdetails.aspx?step=13&amp;sr_num=1-30000000001">Y</a></td></tr>
          <tr><td>19</td><td>Any Active Agreement?</td><td>Y</td><td>Found</td></tr>
        </table>
        """

        mock_client = MagicMock(spec=ReportClient)

        def fake_get(url: str, **kwargs):
            if "casedetails.aspx" in url:
                return FetchResponse(url, url, 200, sr_html)
            if "fourpointentitlementvalidation.aspx" in url:
                return FetchResponse(url, url, 200, fp_html)
            return FetchResponse(url, url, 200, "<html></html>")

        mock_client.get.side_effect = fake_get
        res = self.orch.check_contract(mock_client, "1-30000000001", reference_date=date(2026, 12, 22))
        self.assertEqual(res.verdict, "conditional")
        self.assertEqual(res.can_support, "VERIFY")
        self.assertTrue(any(c["code"] == "false_positive_duplicate_site" for c in res.billable_diagnosis["causes"]))
        self.assertTrue(any(c["code"] == "credit_risk_hold" for c in res.billable_diagnosis["causes"]))

        # Also test flentitlements timeout -> conditional VERIFY instead of false not_covered!
        def fake_get_timeout(url: str, **kwargs):
            if "casedetails.aspx" in url:
                return FetchResponse(url, url, 200, sr_html)
            if "flentitlements.aspx" in url:
                raise RuntimeError("curl exit 28 timeout")
            return FetchResponse(url, url, 200, "<html></html>")

        mock_client.get.side_effect = fake_get_timeout
        res2 = self.orch.check_contract(mock_client, "1-30000000001", reference_date=date(2026, 12, 22))
        self.assertEqual(res2.verdict, "conditional")
        self.assertTrue(len(res2.fetch_warnings) >= 1)
        self.assertEqual([s["step"] for s in res2.check_steps], ["1", "2", "3", "4", "5", "6"])
        self.assertEqual([s["step"] for s in res.check_steps], ["1", "2", "3", "4", "5", "6"])

    def test_site_fl_direct_lookup_and_covered_products_summary(self) -> None:
        self.assertEqual(normalize_fl_number(" 0001234567 "), "0001234567")
        with self.assertRaises(ValueError):
            normalize_fl_number("abc123")

        drill_html = """
        <table>
          <tr><td>0001234567</td><td>Example Bank</td><td>Siebel Parent:</td><td>7770001111</td><td>EXAMPLE HOLDINGS</td></tr>
          <tr><td></td><td>100 Main Plaza</td><td>Customer Alias Tier:</td><td>Global Support</td></tr>
          <tr><td></td><td>Metropolis</td><td></td><td></td></tr>
          <tr><td></td><td>United States</td><td></td><td></td></tr>
          <tr><td>Region:</td><td>NAR</td><td>Credit Risk:</td><td>Y</td></tr>
        </table>
        """
        info = parse_fl_drilldown(drill_html, "0001234567", "https://report.avaya.com/siebelreports/fldrill.aspx?site_id=0001234567")
        self.assertEqual(info["account_name"], "Example Bank")
        self.assertEqual(info["site_country"], "United States")
        self.assertEqual(info["site_address"], "100 Main Plaza, Metropolis, United States")
        self.assertEqual(info["customer_alias_tier"], "Global Support")
        self.assertEqual(info["credit_risk"], "Y")
        self.assertEqual(info["parent_id"], "7770001111")

        sr_sample = """
        <span id="lSRNumber1">1-99999999999</span>
        <span id="lSiteName">Example Bank</span>
        <span id="lFLAddress">100 Main Plaza</span>
        <span id="lFLCityStateZip">Metropolis</span>
        <span id="lFLCountry">United States</span>
        <span id="lCustomerAliasTier">Global Support</span>
        <span id="lCreditRisk">Y</span>
        """
        sr_parsed = parse_case_details(sr_sample, "1-99999999999", "https://report.avaya.com/siebelreports/casedetails.aspx?case_id=1-99999999999")
        self.assertEqual(sr_parsed.site_address, "100 Main Plaza, Metropolis, United States")
        self.assertEqual(sr_parsed.customer_alias_tier, "Global Support")
        self.assertEqual(sr_parsed.credit_risk, "Y")

        flent_html = """
        <table>
          <tr><td>Agreement Details</td></tr>
          <tr><th>Site</th><th>Account</th><th>Agree Num</th><th>Agree Name</th><th>Contract Num</th><th>Contract Line Num</th><th>Subscription ID</th><th>Agree Status</th><th>Agree Start Date</th><th>Agree End Date</th><th>Agree Cancel Date</th><th>Agree Code</th><th>Svc Mat Code</th><th>Svc Mat Desc</th><th>Entitlement Type</th><th>Service Hours</th><th>Co-Delivery Indicator</th><th>Entitlement Fulfilled By</th><th>Entitlement Fulfilled By Name</th></tr>
          <tr><td>0001234567</td><td>Example Bank</td><td>1-100-1</td><td>SA PREFERRED+UA</td><td>0041</td><td>00010</td><td></td><td>Active</td><td>2025-02-01</td><td>2028-03-02</td><td></td><td>PWM</td><td>100</td><td>SA PREF AURA CM R10 CORE</td><td>ASSET</td><td>24x7</td><td>N</td><td></td><td></td></tr>
          <tr><td>0001234567</td><td>Example Bank</td><td>1-100-2</td><td>SUP ADVANTAGE PREFERRED</td><td>0041</td><td>00020</td><td></td><td>Expired</td><td>2025-11-01</td><td>2026-11-05</td><td>2026-11-05</td><td>PWM</td><td>200</td><td>SA PREF ONE-X AGT R2</td><td>ASSET</td><td>8x5</td><td>N</td><td></td><td></td></tr>
        </table>
        """
        mock_client = MagicMock(spec=ReportClient)

        def fake_get(url: str, **kwargs):
            if "fldrill.aspx" in url:
                return FetchResponse(url, url, 200, drill_html)
            if "flentitlements.aspx" in url:
                return FetchResponse(url, url, 200, flent_html)
            return FetchResponse(url, url, 200, "<html></html>")

        mock_client.get.side_effect = fake_get
        site_res = self.orch.check_site(
            mock_client,
            "0001234567",
            product_id="communication_manager",
            service_type_id="break_fix",
            delivery_mode="remote",
            reference_date=date(2026, 12, 22),
        )
        self.assertEqual(site_res.lookup_type, "site")
        self.assertEqual(site_res.site_fl, "0001234567")
        self.assertEqual(len(site_res.check_steps), 6)
        self.assertIn("break_fix", site_res.capability_map)
        prod_ids = {p["product_id"]: p["state"] for p in site_res.site_covered_products}
        self.assertEqual(prod_ids.get("communication_manager"), "active")
        self.assertEqual(prod_ids.get("agent_desktop"), "grace_period")

    def test_step2_uses_deepest_leaf_links_and_step6_attaches_assetdetails(self) -> None:
        sr_html = """
        <span id="lSRNumber1">1-40000000001</span>
        <span id="lSiteName">Acme Corp</span>
        <a href="/siebelreports/flentitlements.aspx?fl=0003334445">Agreements</a>
        <span id="lProduct">AVAYA AURA SESSION MANAGER</span>
        <span id="lOpSkill">Session Manager</span>
        <span id="lType">Break/Fix</span>
        <span id="lSubType">Fault Management</span>
        <span id="lBillable">N</span>
        <span id="lCoDelivery">N</span>
        <span id="lReportedByHasCert">Not Applicable</span>
        """
        flassets_html = """
        <table>
          <tr><th>Product LOB</th><th>Product Group</th><th>Product Family</th><th>Assets</th><th>Qty</th></tr>
          <tr><td>UC</td><td>Aura</td><td>Session Manager</td><td><a href="flproductassets.aspx?fl=0003334445&amp;prod_lob=UC&amp;prod_group=Aura&amp;prod_fam=Session%20Manager">2</a></td><td>2</td></tr>
          <tr><td>UC</td><td>Aura</td><td>Communication Manager</td><td><a href="flproductassets.aspx?fl=0003334445&amp;prod_lob=UC&amp;prod_group=Aura&amp;prod_fam=Communication%20Manager">3</a></td><td>3</td></tr>
        </table>
        """
        flprod_html = """
        <table>
          <tr><th>Asset Num</th><th>Product</th><th>Product ID</th><th>SE Code</th><th>SE ID</th><th>Asset Entitled</th><th>Site Entitled</th></tr>
          <tr><td><a href="assetdetails.aspx?asset=1-SM-101">1-SM-101</a></td><td>AVAYA AURA SESSION MANAGER R10</td><td>100</td><td>SM</td><td></td><td>Y</td><td>Y</td></tr>
          <tr><td><a href="assetdetails.aspx?asset=1-SM-102">1-SM-102</a></td><td>AVAYA AURA SESSION MANAGER R10</td><td>100</td><td>SM</td><td></td><td>Y</td><td>Y</td></tr>
        </table>
        """
        asset_html_tpl = """
        <table id="tDetails">
          <tr><td>Asset Number</td><td>{aid}</td><td>Product Desc</td><td>AVAYA AURA SESSION MANAGER R10</td></tr>
          <tr><td>Operational Skill</td><td>Session Manager</td></tr>
        </table>
        <table id="tEntitlements">
          <tr><th>Entlmnt Name</th><th>Agrmnt Name</th><th>Start Date</th><th>End Date</th><th>Status</th><th>Service Hrs</th><th>Type</th><th>Metrics</th></tr>
          <tr><td>Fault Management</td><td>SA PREFERRED+UA</td><td>1/1/2026 12:00:00 AM</td><td>12/31/2027 11:59:59 PM</td><td>Active</td><td>24x7</td><td>Remote Support</td><td>N</td></tr>
        </table>
        """

        mock_client = MagicMock(spec=ReportClient)

        def fake_get(url: str, **kwargs):
            if "casedetails.aspx" in url:
                return FetchResponse(url, url, 200, sr_html)
            if "flassets.aspx" in url:
                return FetchResponse(url, url, 200, flassets_html)
            if "flproductassets.aspx" in url:
                return FetchResponse(url, url, 200, flprod_html)
            if "asset=1-SM-101" in url:
                return FetchResponse(url, url, 200, asset_html_tpl.format(aid="1-SM-101"))
            if "asset=1-SM-102" in url:
                return FetchResponse(url, url, 200, asset_html_tpl.format(aid="1-SM-102"))
            return FetchResponse(url, url, 200, "<html></html>")

        mock_client.get.side_effect = fake_get
        res = self.orch.check_contract(mock_client, "1-40000000001", reference_date=date(2026, 12, 22))
        self.assertEqual(res.verdict, "covered")

        step2 = next(s for s in res.check_steps if s["step"] == "2")
        s2_urls = [l["url"] for l in step2["links"]]
        # Must contain deepest leaf links (assetdetails.aspx AND flproductassets.aspx), NOT top-level flassets.aspx
        self.assertTrue(any("assetdetails.aspx?asset=1-SM-101" in u for u in s2_urls))
        self.assertTrue(any("assetdetails.aspx?asset=1-SM-102" in u for u in s2_urls))
        self.assertTrue(any("flproductassets.aspx" in u for u in s2_urls))
        self.assertFalse(any("flassets.aspx" in u for u in s2_urls))

        step6 = next(s for s in res.check_steps if s["step"] == "6")
        s6_urls = [l["url"] for l in step6["links"]]
        self.assertTrue(any("assetdetails.aspx?asset=1-SM-101" in u for u in s6_urls))
        self.assertTrue(any("assetdetails.aspx?asset=1-SM-102" in u for u in s6_urls))

    def test_no_asset_sr_with_billable_y_explicitly_states_no_asset_and_exposes_recommended_assets(self) -> None:
        sr_html = """
        <span id="lSRNumber1">1-45000000001</span>
        <span id="lSiteName">Acme Corp</span>
        <a href="/siebelreports/flentitlements.aspx?fl=0003334445">Agreements</a>
        <span id="lProduct">AVAYA AURA SESSION MANAGER</span>
        <span id="lOpSkill">Session Manager</span>
        <span id="lType">Break/Fix</span>
        <span id="lSubType">Fault Management</span>
        <span id="lBillable">Y</span>
        <span id="lOverride">N</span>
        <span id="lCoDelivery">N</span>
        <span id="lReportedByHasCert">Not Applicable</span>
        """
        flassets_html = """
        <table>
          <tr><th>Product LOB</th><th>Product Group</th><th>Product Family</th><th>Assets</th><th>Qty</th></tr>
          <tr><td>UC</td><td>Aura</td><td>Session Manager</td><td><a href="flproductassets.aspx?fl=0003334445&amp;prod_lob=UC&amp;prod_group=Aura&amp;prod_fam=Session%20Manager">3</a></td><td>3</td></tr>
        </table>
        """
        flprod_html = """
        <table>
          <tr><th>Asset Num</th><th>Product</th><th>Product ID</th><th>SE Code</th><th>SE ID</th><th>Asset Entitled</th><th>Site Entitled</th></tr>
          <tr><td><a href="assetdetails.aspx?asset=1-SM-201">1-SM-201</a></td><td>AVAYA AURA SESSION MANAGER R10</td><td>100</td><td>SM</td><td></td><td>Y</td><td>Y</td></tr>
          <tr><td><a href="assetdetails.aspx?asset=1-SM-202">1-SM-202</a></td><td>AVAYA AURA SESSION MANAGER R10</td><td>100</td><td>SM</td><td></td><td>Y</td><td>Y</td></tr>
          <tr><td><a href="assetdetails.aspx?asset=1-CM-999">1-CM-999</a></td><td>DL360G7 SERVER CM SIMPLEX/DUPLEX</td><td>101</td><td>VCM</td><td></td><td>Y</td><td>Y</td></tr>
          <tr><td><a href="assetdetails.aspx?asset=1-SM-203">1-SM-203</a></td><td>AVAYA AURA SESSION MANAGER R10</td><td>100</td><td>SM</td><td></td><td>N</td><td>N</td></tr>
        </table>
        """
        fp_html = """
        <table>
          <tr><th>Step</th><th>Validation Description</th><th>Y/N</th><th>Recommendation/Report Explanation</th></tr>
          <tr><td>0</td><td>SR Is Entitled?</td><td>N</td><td>Not entitled</td></tr>
          <tr><td>2</td><td>Active Agreement found for asset?</td><td>Y</td><td><a href="assetdetails.aspx?asset=1-CM-888">Y</a></td></tr>
        </table>
        """
        cm_other_html = """
        <table id="tDetails">
          <tr><td>Asset Number</td><td>1-CM-888</td><td>Product Desc</td><td>AVAYA AURA COMMUNICATION MANAGER R10</td></tr>
          <tr><td>Operational Skill</td><td>Communication Manager</td><td>SE Code</td><td>VCM</td></tr>
        </table>
        <table id="tEntitlements">
          <tr><th>Entlmnt Name</th><th>Agrmnt Name</th><th>Start Date</th><th>End Date</th><th>Status</th><th>Service Hrs</th><th>Type</th><th>Metrics</th></tr>
          <tr><td>Fault Management</td><td>SA PREFERRED+UA</td><td>1/1/2026 12:00:00 AM</td><td>12/31/2027 11:59:59 PM</td><td>Active</td><td>24x7</td><td>Remote Support</td><td>N</td></tr>
        </table>
        """
        asset_html_tpl = """
        <table id="tDetails">
          <tr><td>Asset Number</td><td>{aid}</td><td>Product Desc</td><td>AVAYA AURA SESSION MANAGER R10</td></tr>
          <tr><td>Operational Skill</td><td>Session Manager</td></tr>
        </table>
        <table id="tEntitlements">
          <tr><th>Entlmnt Name</th><th>Agrmnt Name</th><th>Start Date</th><th>End Date</th><th>Status</th><th>Service Hrs</th><th>Type</th><th>Metrics</th></tr>
          <tr><td>Fault Management</td><td>SA PREFERRED+UA</td><td>1/1/2026 12:00:00 AM</td><td>12/31/2027 11:59:59 PM</td><td>Active</td><td>24x7</td><td>Remote Support</td><td>N</td></tr>
        </table>
        """
        unentitled_tpl = """
        <table id="tDetails">
          <tr><td>Asset Number</td><td>1-SM-203</td><td>Product Desc</td><td>AVAYA AURA SESSION MANAGER R10</td></tr>
          <tr><td>Operational Skill</td><td>Session Manager</td></tr>
        </table>
        <table id="tEntitlements"></table>
        """
        mock_client = MagicMock(spec=ReportClient)

        def fake_get(url: str, **kwargs):
            if "casedetails.aspx" in url:
                return FetchResponse(url, url, 200, sr_html)
            if "fourpointentitlementvalidation.aspx" in url:
                return FetchResponse(url, url, 200, fp_html)
            if "flassets.aspx" in url:
                return FetchResponse(url, url, 200, flassets_html)
            if "flproductassets.aspx" in url:
                return FetchResponse(url, url, 200, flprod_html)
            if "asset=1-CM-888" in url:
                return FetchResponse(url, url, 200, cm_other_html)
            if "asset=1-SM-201" in url:
                return FetchResponse(url, url, 200, asset_html_tpl.format(aid="1-SM-201"))
            if "asset=1-SM-202" in url:
                return FetchResponse(url, url, 200, asset_html_tpl.format(aid="1-SM-202"))
            if "asset=1-SM-203" in url:
                return FetchResponse(url, url, 200, unentitled_tpl)
            return FetchResponse(url, url, 200, "<html></html>")

        mock_client.get.side_effect = fake_get
        res = self.orch.check_contract(mock_client, "1-45000000001", reference_date=date(2026, 12, 22))
        self.assertEqual(res.verdict, "conditional")
        self.assertEqual(res.can_support, "VERIFY")
        self.assertIn("No Asset on SR", res.verdict_title)
        self.assertIn("no Asset", res.verdict_summary)
        # MUST include ONLY Session Manager entitled assets — NEVER CM 1-CM-888 (from 4-Point) or 1-CM-999 (same bucket)
        rec_nums = [a["asset_num"] for a in res.recommended_assets]
        self.assertEqual(rec_nums, ["1-SM-201", "1-SM-202"])
        self.assertTrue(any("No Asset on SR" in c["title"] for c in res.billable_diagnosis["causes"]))

    def test_alternate_product_never_contaminates_with_unrelated_cm_assets_or_generic_agreements(self) -> None:
        """Regression test for alternate-product isolation:
        - Converged Voice bucket has active CM DL360G7 servers (entitled=Y)
        - UC Platforms bucket has only an EXPIRED Session Manager asset (expired > 2 mo)
        - Site agreements have active AACC contracts sharing generic Agree Name 'SUP ADVANTAGE ESSENTIAL CO-DEL'
        Must return NOT COVERED (Expired), NEVER match CM servers or AACC contracts!
        """
        sr_html = """
        <span id="lSRNumber1">1-50000000001</span>
        <span id="lSiteName">Test Site</span>
        <a href="/siebelreports/flentitlements.aspx?fl=0004445556">Agreements</a>
        <span id="lProduct">DL360G7 SERVER CM S/D/MBT/SBC</span>
        <a href="/siebelreports/assetdetails.aspx?asset=1-CM-1">DL360G7</a>
        <span id="lOpSkill">Communication Manager</span>
        <span id="lType">Break/Fix</span>
        <span id="lSubType">Fault Management</span>
        <span id="lBillable">N</span>
        <span id="lCoDelivery">Y</span>
        <span id="lReportedByHasCert">Not Applicable</span>
        """
        flassets_html = """
        <table>
          <tr><th>Product LOB</th><th>Product Group</th><th>Product Family</th><th>Assets</th><th>Qty</th></tr>
          <tr><td>UC</td><td>Converged</td><td>Converged Voice</td><td><a href="flproductassets.aspx?fl=0004445556&amp;prod_fam=Converged+Voice">159</a></td><td>159</td></tr>
          <tr><td>UC</td><td>Converged</td><td>UC Platforms</td><td><a href="flproductassets.aspx?fl=0004445556&amp;prod_fam=UC+Platforms">8</a></td><td>8</td></tr>
        </table>
        """
        cv_html = """
        <table>
          <tr><th>Asset Num</th><th>Product</th><th>Product ID</th><th>SE Code</th><th>SE ID</th><th>Asset Entitled</th><th>Site Entitled</th></tr>
          <tr><td><a href="assetdetails.aspx?asset=1-CM-1">1-CM-1</a></td><td>DL360G7 SERVER CM SIMPLEX/DUPLEX/MBT/SBC</td><td>100</td><td>VCM</td><td>1001</td><td>Y</td><td>Y</td></tr>
          <tr><td><a href="assetdetails.aspx?asset=1-CM-2">1-CM-2</a></td><td>DL360G7 SERVER CM SIMPLEX/DUPLEX/MBT/SBC</td><td>100</td><td>VSP</td><td>1002</td><td>Y</td><td>Y</td></tr>
        </table>
        """
        ucp_html = """
        <table>
          <tr><th>Asset Num</th><th>Product</th><th>Product ID</th><th>SE Code</th><th>SE ID</th><th>Asset Entitled</th><th>Site Entitled</th></tr>
          <tr><td><a href="assetdetails.aspx?asset=1-SM-EXP">1-SM-EXP</a></td><td>ENT ED R6 SESSION MGR SIP CONNECTION R6 LIC /E LIC:DS</td><td>200</td><td></td><td></td><td>N</td><td>N</td></tr>
        </table>
        """
        cm_asset_html = """
        <table id="tDetails">
          <tr><td>Asset Number</td><td>1-CM-1</td><td>Product Desc</td><td>DL360G7 SERVER CM SIMPLEX/DUPLEX/MBT/SBC</td></tr>
          <tr><td>Operational Skill</td><td>Communication Manager</td><td>SE Code</td><td>VCM</td></tr>
        </table>
        <table id="tEntitlements">
          <tr><th>Entlmnt Name</th><th>Agrmnt Name</th><th>Start Date</th><th>End Date</th><th>Status</th><th>Service Hrs</th><th>Type</th><th>Metrics</th></tr>
          <tr><td>Fault Management</td><td>SUP ADV PART RPL CO-DEL NBD</td><td>9/1/2026 12:00:00 AM</td><td>9/2/2027 11:59:59 PM</td><td>Active</td><td>8x5</td><td>Remote Support</td><td>N</td></tr>
        </table>
        """
        sm_asset_html = """
        <table id="tDetails">
          <tr><td>Asset Number</td><td>1-SM-EXP</td><td>Product Desc</td><td>ENT ED R6 SESSION MGR SIP CONNECTION R6 LIC /E LIC:DS</td></tr>
          <tr><td>Operational Skill</td><td>System Manager</td></tr>
        </table>
        <table id="tEntitlements">
          <tr><th>Entlmnt Name</th><th>Agrmnt Name</th><th>Start Date</th><th>End Date</th><th>Status</th><th>Service Hrs</th><th>Type</th><th>Metrics</th></tr>
          <tr><td>Fault Management</td><td>SUP ADVANTAGE ESSENTIAL CO-DEL</td><td>9/1/2025 12:00:00 AM</td><td>9/2/2026 11:59:59 PM</td><td>Expired</td><td>8x5</td><td>Remote Support</td><td>N</td></tr>
        </table>
        """
        flent_html = """
        <table>
          <tr><td>Agreement Details</td></tr>
          <tr><th>Site</th><th>Account</th><th>Agree Num</th><th>Agree Name</th><th>Contract Num</th><th>Contract Line Num</th><th>Subscription ID</th><th>Agree Status</th><th>Agree Start Date</th><th>Agree End Date</th><th>Agree Cancel Date</th><th>Agree Code</th><th>Svc Mat Code</th><th>Svc Mat Desc</th><th>Entitlement Type</th><th>Service Hours</th><th>Co-Delivery Indicator</th><th>Entitlement Fulfilled By</th><th>Entitlement Fulfilled By Name</th></tr>
          <tr><td>0004445556</td><td>Test Site</td><td>1-70000000-75</td><td>SUP ADVANTAGE ESSENTIAL CO-DEL</td><td>0041</td><td>00010</td><td></td><td>Active</td><td>2026-09-01</td><td>2027-09-02</td><td></td><td>C/D</td><td>100</td><td>SA ESS C/D AURACC6 SUPERVISOR PT 1YPP</td><td>ASSET</td><td>8x5</td><td>Y</td><td>BP1</td><td>Partner</td></tr>
          <tr><td>0004445556</td><td>Test Site</td><td>1-70000000-76</td><td>SUP ADV PART RPL CO-DEL NBD</td><td>0041</td><td>00020</td><td></td><td>Active</td><td>2026-09-01</td><td>2027-09-02</td><td></td><td>C/D</td><td>101</td><td>SA PARTS NBD C/D CM MED SRV 1YPP</td><td>ASSET</td><td>8x5</td><td>Y</td><td>BP1</td><td>Partner</td></tr>
        </table>
        """

        mock_client = MagicMock(spec=ReportClient)

        def fake_get(url: str, **kwargs):
            if "casedetails.aspx" in url:
                return FetchResponse(url, url, 200, sr_html)
            if "flentitlements.aspx" in url:
                return FetchResponse(url, url, 200, flent_html)
            if "flassets.aspx" in url:
                return FetchResponse(url, url, 200, flassets_html)
            if "Converged+Voice" in url:
                return FetchResponse(url, url, 200, cv_html)
            if "UC+Platforms" in url:
                return FetchResponse(url, url, 200, ucp_html)
            if "asset=1-CM-" in url:
                return FetchResponse(url, url, 200, cm_asset_html)
            if "asset=1-SM-EXP" in url:
                return FetchResponse(url, url, 200, sm_asset_html)
            return FetchResponse(url, url, 200, "<html></html>")

        mock_client.get.side_effect = fake_get
        res = self.orch.check_contract(
            mock_client,
            "1-50000000001",
            product_id="session_manager",
            reference_date=date(2026, 12, 22),
        )
        self.assertEqual(res.verdict, "not_covered")
        self.assertEqual(res.can_support, "NO")
        # Only the genuine SM asset should be inspected — NEVER the CM DL360G7 servers
        self.assertEqual([a["asset_num"] for a in res.matched_assets], ["1-SM-EXP"])
        # Zero AACC / CM agreements should contaminate Session Manager
        self.assertEqual(res.matched_agreements, [])
        step6 = next(s for s in res.check_steps if s["step"] == "6")
        self.assertEqual(step6["links"], [])

    def test_parts_rpl_never_grants_upgrades_and_ipo_rts_apr_grants_parts(self) -> None:
        from app.engine.scope_evaluator import capabilities_for_agreement
        from app.engine.product_matcher import match_site_agreements_for_product

        parts_ag = SiteAgreement(
            site="0004445556", account="Test", agree_num="1-70000000-76", agree_url="",
            agree_name="SUP ADV PART RPL CO-DEL NBD", contract_num="0041", contract_line_num="10",
            subscription_id="", agree_status="Active", start_date="2026-09-01", end_date="2027-09-02",
            cancel_date="", agree_code="C/D", svc_mat_code="100", svc_mat_desc="SA PARTS NBD C/D CM MED SRV 1YPP",
            entitlement_type="ASSET", service_hours="8x5", co_delivery="Y", fulfilled_by_id="", fulfilled_by_name="",
        )
        caps_parts = capabilities_for_agreement(parts_ag, self.cfg)
        self.assertIn("parts_replacement", caps_parts)
        self.assertNotIn("upgrades", caps_parts)

        ipo_apr_ag = SiteAgreement(
            site="0005556667", account="Test", agree_num="1-70000001-222", agree_url="",
            agree_name="IPO RTS APR NBD", contract_num="0041", contract_line_num="10",
            subscription_id="", agree_status="Active", start_date="2026-06-01", end_date="2027-06-02",
            cancel_date="", agree_code="IPO", svc_mat_code="100", svc_mat_desc="IPO RTS 24X7 APR NBD - 500 V2 1YPP",
            entitlement_type="ASSET", service_hours="24x7", co_delivery="N", fulfilled_by_id="", fulfilled_by_name="",
        )
        caps_ipo = capabilities_for_agreement(ipo_apr_ag, self.cfg)
        self.assertIn("parts_replacement", caps_ipo)
        self.assertIn("break_fix", caps_ipo)

        # AWE agreement must match wfo_wfm_verint and NOT leak into tn_circuit_packs via shared Agree Name
        awe_ag = SiteAgreement(
            site="0006667778", account="Test", agree_num="1-70000002-292", agree_url="",
            agree_name="SUP ADVANTAGE PREFERRED", contract_num="0041", contract_line_num="10",
            subscription_id="", agree_status="Active", start_date="2026-05-01", end_date="2029-05-02",
            cancel_date="", agree_code="PREF", svc_mat_code="100", svc_mat_desc="SA PREF AWE R15/20 REDUN CR PKG 3YAN",
            entitlement_type="ASSET", service_hours="24x7", co_delivery="N", fulfilled_by_id="", fulfilled_by_name="",
        )
        tn_def = self.cfg.products_by_id["tn_circuit_packs"]
        wfo_def = self.cfg.products_by_id["wfo_wfm_verint"]
        self.assertEqual(
            match_site_agreements_for_product(
                [awe_ag], tn_def,
                matched_agreement_keys_from_assets={("SUP ADVANTAGE PREFERRED", "2029-05-02")},
                use_sr_agreement=False, cfg=self.cfg,
            ),
            [],
        )
        self.assertEqual(
            len(match_site_agreements_for_product([awe_ag], wfo_def, use_sr_agreement=False, cfg=self.cfg)),
            1,
        )

    def test_specific_boards_and_cc_inference_and_session_lock_detection(self) -> None:
        from app.engine.product_matcher import infer_product_id
        from app.models import SRDetails

        samples = [
            ("MM717 24PT DCP MEDIA MODULE NON GSA", "Gateways", "", "mm717_media_module"),
            ("MM711 ANLG MEDIA MODULE - NON GSA", "Gateways", "", "mm711_media_module"),
            ("MM716 ANLG MEDIA MODULE 24 FXS RHS", "Gateways", "", "mm716_media_module"),
            ("MM710B E1/T1 MEDIA MODULE - NON GSA", "Gateways", "", "mm710_media_module"),
            ("C-LAN INTERFACE CIRCUIT PACK TN799DP", "Gateways", "", "tn_circuit_packs"),
            ("G450 R2 POWER SUPPLY", "Gateways", "", "gateway_psu_dsp_fru"),
            ("IPO IP500V2 COMBO CARD ATM V2", "IP Office", "", "ip500_cards_modules"),
            ("CBA R5 EA PORT NEW/ADD LIC", "Advanced Application Support", "CBA", "callback_assist"),
            ("AURA WEBLM LIC MANGER R7 VE VAPP LIC", "System Manager", "VWEBLM", "weblm"),
            ("AAWG CONCUR VRTL ENDPOINTS LIC", "Avaya Aura Services", "AAWG", "aawg"),
            ("ACCS R7 BASE SFTW BNDL LIC", "Aura Contact Center", "ACCS", "accs"),
            ("AWE 15.2 20.1 APPL TRACKING CODE", "Workforce Management", "ACRA", "wfo_wfm_verint"),
            ("AAMS R10 DSP CHANNEL LICENSE", "CM Services", "AAMS", "media_server"),
        ]
        for prod, skill, se, expected in samples:
            got = infer_product_id(SRDetails(sr_number="1-1", url="", product=prod, operational_skill=skill, se_code=se), self.cfg)
            self.assertEqual(got, expected, f"Failed for {prod} / {skill} / {se}")


class TestUsageAnalyticsStore(unittest.TestCase):
    def test_usage_store_records_filters_billable_and_exports_csv(self) -> None:
        from app.usage_store import UsageStore

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "usage.db"
            store = UsageStore(db_path)

            store.record_event(
                handle="eng1",
                display_name="ALICE ENGINEER",
                action="login",
                client_ip="10.0.0.10",
            )
            store.record_event(
                handle="eng1",
                display_name="ALICE ENGINEER",
                action="check_sr",
                lookup_type="sr",
                sr_number="1-10000000001",
                site_fl="0001234567",
                account_name="Example Corp",
                product_id="communication_manager",
                product_label="Communication Manager",
                service_type="Break/Fix",
                delivery_mode="remote",
                verdict="conditional",
                billable_flag="Y",
                duration_ms=4200,
                client_ip="10.0.0.10",
            )
            store.record_event(
                handle="eng2",
                display_name="BOB SUPPORT",
                action="check_sr",
                lookup_type="sr",
                sr_number="1-10000000002",
                site_fl="0009876543",
                account_name="=EVIL_FORMULA()",
                product_id="session_manager",
                product_label="Session Manager",
                service_type="Break/Fix",
                delivery_mode="remote",
                verdict="covered",
                billable_flag="N",
                duration_ms=3100,
                client_ip="10.0.0.11",
            )
            store.record_event(
                handle="eng1",
                display_name="ALICE ENGINEER",
                action="check_site",
                lookup_type="site",
                site_fl="0001234567",
                account_name="Example Corp",
                product_id="gateways",
                product_label="Gateways",
                service_type="Parts Replacement",
                delivery_mode="parts",
                verdict="grace_period",
                duration_ms=2800,
                client_ip="10.0.0.10",
            )

            dash = store.get_dashboard(days=30, active_sessions=3)
            self.assertEqual(dash["summary"]["total_checks"], 3)
            self.assertEqual(dash["summary"]["sr_checks"], 2)
            self.assertEqual(dash["summary"]["site_checks"], 1)
            self.assertEqual(dash["summary"]["unique_users"], 2)
            self.assertEqual(dash["summary"]["unique_srs"], 2)
            self.assertEqual(dash["summary"]["billable_y"], 1)
            self.assertEqual(dash["summary"]["billable_n"], 1)
            self.assertEqual(dash["summary"]["active_sessions"], 3)

            # By-user ordering: ENG1 (2 checks) before ENG2 (1 check)
            self.assertEqual(dash["by_user"][0]["handle"], "ENG1")
            self.assertEqual(dash["by_user"][0]["check_count"], 2)
            self.assertEqual(dash["by_user"][0]["login_count"], 1)

            # Filter by billable=Y returns only SR 1-10000000001
            only_y = store.get_dashboard(days=30, billable="Y")
            self.assertEqual(only_y["summary"]["total_checks"], 1)
            self.assertEqual(only_y["recent_checks"][0]["sr_number"], "1-10000000001")
            self.assertEqual(only_y["recent_checks"][0]["billable_flag"], "Y")

            # Filter by billable=N returns only SR 1-10000000002
            only_n = store.get_dashboard(days=30, billable="N")
            self.assertEqual(only_n["summary"]["total_checks"], 1)
            self.assertEqual(only_n["recent_checks"][0]["sr_number"], "1-10000000002")
            self.assertEqual(only_n["recent_checks"][0]["billable_flag"], "N")

            # CSV export includes Billable Flag column and neutralizes leading '='
            csv_text = store.export_csv(days=30)
            self.assertIn("Billable Flag", csv_text.splitlines()[0])
            self.assertIn("'=EVIL_FORMULA()", csv_text)

            # Excluding admin handle filters out admin from summary, by_user, logs, and CSV
            no_admin = store.get_dashboard(days=30, exclude_handles={"ENG1"})
            self.assertEqual(no_admin["summary"]["total_checks"], 1)
            self.assertEqual(no_admin["summary"]["unique_users"], 1)
            self.assertEqual([u["handle"] for u in no_admin["by_user"]], ["ENG2"])
            self.assertEqual([r["sr_number"] for r in no_admin["recent_checks"]], ["1-10000000002"])
            csv_no_admin = store.export_csv(days=30, exclude_handles={"ENG1"})
            self.assertNotIn("ENG1", csv_no_admin)
            self.assertIn("ENG2", csv_no_admin)


class TestEnglishOnlyUIAndRuntime(unittest.TestCase):
    def test_zero_chinese_characters_in_app_and_config(self) -> None:
        root = Path(__file__).resolve().parent.parent
        cjk_re = re.compile(r"[\u4e00-\u9fff]")
        targets = [
            *sorted((root / "config").glob("*.json")),
            *sorted((root / "app" / "static").glob("*")),
            *sorted((root / "app" / "api").glob("*.py")),
            *sorted((root / "app" / "engine").glob("*.py")),
            *sorted((root / "app" / "auth").glob("*.py")),
            *sorted((root / "app" / "parsers").glob("*.py")),
            root / "app" / "models.py",
            root / "app" / "main.py",
            root / "app" / "usage_store.py",
            root / "app" / "config_loader.py",
        ]
        offenders: list[str] = []
        for path in targets:
            if not path.is_file():
                continue
            txt = path.read_text(encoding="utf-8")
            if cjk_re.search(txt):
                offenders.append(str(path.relative_to(root)))
        self.assertEqual(offenders, [], f"Chinese characters found in: {offenders}")


if __name__ == "__main__":
    unittest.main()

"""Shared data models for Avaya Contract Checker."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class EvidenceLink:
    label: str
    url: str


@dataclass
class SRDetails:
    sr_number: str
    url: str
    account_name: str = ""
    site_fl: str = ""
    site_address: str = ""
    site_country: str = ""
    customer_alias_tier: str = ""
    parent_id: str = ""
    parent_name: str = ""
    current_site_time: str = ""
    utc_offset: str = ""
    timezone: str = ""
    date_created: str = ""
    product: str = ""
    operational_skill: str = ""
    asset_number: str = ""
    asset_url: str = ""
    se_code: str = ""
    seid: str = ""
    asset_subscription: str = ""
    agreement_number: str = ""
    agreement_url: str = ""
    agreement_name: str = ""
    agreement_code: str = ""
    agreement_status: str = ""
    entitlement_name: str = ""
    entitlement_type: str = ""
    entitlement_start_date: str = ""
    entitlement_end_date: str = ""
    entitlement_status: str = ""
    service_hours: str = ""
    co_delivery: str = ""
    billable: str = ""
    override: str = ""
    credit_risk: str = ""
    sr_type: str = ""
    service_action: str = ""
    status: str = ""
    sub_status: str = ""
    severity: str = ""
    reported_by_name: str = ""
    reported_by_email: str = ""
    reported_by_bp_link_id: str = ""
    reported_by_has_cert: str = ""
    cert_contacts_url: str = ""
    in_support_of_site: str = ""
    in_support_of_name: str = ""
    description_preview: str = ""
    inferred_product_id: str = ""
    inferred_service_type_id: str = ""
    inferred_delivery_mode: str = "remote"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SiteAgreement:
    site: str
    account: str
    agree_num: str
    agree_url: str
    agree_name: str
    contract_num: str
    contract_line_num: str
    subscription_id: str
    agree_status: str
    start_date: str
    end_date: str
    cancel_date: str
    agree_code: str
    svc_mat_code: str
    svc_mat_desc: str
    entitlement_type: str
    service_hours: str
    co_delivery: str
    fulfilled_by_id: str
    fulfilled_by_name: str
    # Computed fields populated by rule engine
    term_state: str = ""          # active | grace_period | pending_soon | expired | cancelled | unknown
    days_expired: int | None = None
    grace_until: str = ""
    grace_days_remaining: int | None = None
    match_reason: str = ""
    capabilities: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AssetEntitlement:
    entitlement_name: str
    agreement_name: str
    start_date: str
    end_date: str
    status: str
    service_hours: str
    entitlement_type: str
    metrics: str = ""
    term_state: str = ""
    days_expired: int | None = None
    grace_until: str = ""
    grace_days_remaining: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AssetSummary:
    asset_num: str
    url: str
    product_desc: str = ""
    product_id: str = ""
    operational_skill: str = ""
    lob: str = ""
    product_group: str = ""
    product_family: str = ""
    se_code: str = ""
    seid: str = ""
    asset_status: str = ""
    asset_entitled: str = ""
    site_entitled: str = ""
    sales_status: str = ""
    end_of_sale_date: str = ""
    eoms_sw_date: str = ""
    eoms_hw_date: str = ""
    targeted_eoss_date: str = ""
    actual_eoss_date: str = ""
    entitlements: list[AssetEntitlement] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return d


@dataclass
class ProductFamilyBucket:
    product_lob: str
    product_group: str
    product_family: str
    asset_count: int
    qty: int
    url: str


@dataclass
class AgreementAssetRow:
    agree_num: str
    agree_name: str
    agree_status: str
    agree_start_date: str
    agree_end_date: str
    asset_num: str
    quantity: str
    material_code: str
    material_desc: str
    se_code: str
    seid: str


@dataclass
class FourPointStep:
    step: str
    description: str
    result: str
    explanation: str
    links: list[str] = field(default_factory=list)


@dataclass
class AuditTrailEntry:
    record_type: str
    table_rec_id: str
    object_name: str
    old_value: str
    new_value: str
    action: str
    audit_src: str
    created: str
    user_login: str


@dataclass
class CoDeliveryInfo:
    is_codelivery: bool = False
    fulfilled_by_names: list[str] = field(default_factory=list)
    reported_by_has_cert: str = ""
    bp_link_id: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScopeMatrix:
    break_fix: dict[str, Any] = field(default_factory=dict)
    parts_replacement: dict[str, Any] = field(default_factory=dict)
    onsite_support: dict[str, Any] = field(default_factory=dict)
    password_reset: dict[str, Any] = field(default_factory=dict)
    updates_upgrades: dict[str, Any] = field(default_factory=dict)
    consultation_mac: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ContractCheckResult:
    sr_number: str
    query_mode: str              # "default_sr_product" | "alternate_product" | "site_direct"
    selected_product_id: str
    selected_product_label: str
    selected_service_type_id: str
    selected_service_type_label: str
    selected_delivery_mode: str  # "remote" | "onsite" | "parts" | "onsite_and_parts"
    checked_at: str

    # Top-level verdict: covered | grace_period | conditional | not_covered
    verdict: str
    verdict_title: str
    verdict_summary: str
    can_support: str             # "YES" | "GRACE_PERIOD" | "VERIFY" | "NO"

    lookup_type: str = "sr"      # "sr" | "site"
    site_fl: str = ""
    # Key extracted metrics for dashboard cards
    best_service_hours: str = ""
    service_hours_note: str = ""
    contract_status: str = ""
    expiration_date: str = ""
    grace_period_active: bool = False
    grace_period_note: str = ""
    asset_match_level: str = ""  # exact_asset | alternate_asset | sitewide | site_agreement_only | unentitled_asset | none

    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    next_actions: list[str] = field(default_factory=list)
    check_steps: list[dict[str, Any]] = field(default_factory=list)

    sr: dict[str, Any] = field(default_factory=dict)
    scope_matrix: dict[str, Any] = field(default_factory=dict)
    capability_map: dict[str, dict[str, Any]] = field(default_factory=dict)
    site_covered_products: list[dict[str, Any]] = field(default_factory=list)
    matched_agreements: list[dict[str, Any]] = field(default_factory=list)
    matched_assets: list[dict[str, Any]] = field(default_factory=list)
    recommended_assets: list[dict[str, str]] = field(default_factory=list)
    site_agreement_stats: dict[str, int] = field(default_factory=dict)
    co_delivery: dict[str, Any] = field(default_factory=dict)
    four_point: dict[str, Any] = field(default_factory=dict)
    billable_diagnosis: dict[str, Any] = field(default_factory=dict)
    lifecycle_warnings: list[str] = field(default_factory=list)
    fetch_warnings: list[str] = field(default_factory=list)
    audit_trail: list[dict[str, Any]] = field(default_factory=list)
    special_handling_notes: list[dict[str, str]] = field(default_factory=list)
    evidence_links: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

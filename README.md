# Avaya Contract & Entitlement Checker

A **deterministic, zero-AI-runtime, strictly read-only** internal web application for verifying customer contracts, asset entitlements, SLA service hours, grace periods, and billing anomalies directly against `https://report.avaya.com`.

Built for Avaya technical support teams to replace slow, error-prone manual lookups across multiple Siebel Report pages with a single fast, auditable workflow.

---

## Key Capabilities

- **Personal Global Handle Sign-In (NTLM)**:
  - Engineers authenticate with their own Avaya Global Handle and `report.avaya.com` password.
  - Credentials stay strictly in server RAM (`curl --config -` over `stdin`), are never written to disk or logs, and are wiped on **Sign Out** or after 30 minutes of inactivity.
  - Displays the engineer's full name and handle from `employeedrill.aspx`, with per-`(IP, Handle)` login rate limiting to prevent AD lockouts.
- **Dual Lookup Modes**:
  - **By SR Number**: Auto-loads SR metadata (`Account`, `Site FL`, `Site Address`, `Customer Alias Tier`, `Product`, `Operational Skill`, `Asset/SEID`, `Agreement #`, `Flags` with high-visibility red `CreditRisk=Y` highlighting) and infers default product, service type, and delivery mode.
  - **By Site FL**: Check contracts directly by Sold-To FL (6–12 digits) without an SR—ideal for pre-case verification or investigating Duplicate Sites.
- **Fixed, Typo-Proof Catalogs**:
  - **64 curated Avaya products** (`config/products.json`) organized into searchable categories—covering UC Core, **11 Gateway Media Module / Board / FRU families** (`MM710`, `MM711`, `MM712/714`, `MM716`, `MM717`, `MM720/722`, `MM760`, `TN` Circuit Packs, PSU/DSP FRUs, `IP500` cards), **18 Contact Center products** (`Elite`, `CIE`, `AACC`, `ACCS`, `AEP/Voice Portal`, `POM`, `Proactive Contact`, `CMS`, `Oceana`, `Workspaces`, `Oceanalytics`, `ACM`, `Callback Assist`, `WFO/WFM/AWE/ACR/Verint`, `NICE`, `IC/OA/BA`, `Avaya IQ`, `ACI`, `CRM Connector`), Messaging, Endpoints, SMB, Cloud, and Heritage platforms.
  - **12 fixed Service Types** & **4 Delivery Modes** (`Remote Only`, `Parts Replacement`, `On-Site Dispatch`, `On-Site + Parts`) with **instant client-side recalculation** when switching service or delivery mode on the same product.
  - **Site Covered Products quick pills**: Highlights Active and Grace-Period products owned at the site so engineers can switch products in one click when a customer opened an SR under the wrong product.
- **Deterministic Entitlement & Policy Engine**:
  - **Exact 2-Calendar-Month Grace Period**: Applied uniformly across all service types, properly distinguishing Siebel normal expiration (`Cancel Date == End Date`) from early cancellations.
  - **Multi-Contract & SLA Evaluation**: Separately tracks Break/Fix, Parts Replacement, On-Site Support, Password Reset, Updates/Upgrades, and FAQ/MAC/PS (including mixed `24x7` remote + `8x5` onsite/parts contracts and Middle East `Sun–Thu` hours).
  - **Cross-Product Isolation**: Enforces pure product-identity matching (`asset_product_match_score > 0`) and `(Agree Name, End Date)` + cross-product exclusion so sibling products in shared families (e.g., CM vs. Session Manager vs. MM717 in `Converged Voice`) never contaminate each other.
  - **Billable=Y & Risk Triage**: Identifies false-positive `Billable=Y` flags (missing/wrong asset, 4-Point alternate assets, CIS/APS agreements, Duplicate Sites), `NO ASSETS NOT SITEWIDE` traps, Co-Delivery partner/contact certification clues, Credit Risk holds, and native **EOMS/EOSS lifecycle warnings** parsed directly from `assetdetails.aspx`.
- **Visual 6-Step Verification Trace & Quick Asset Copy**:
  - Renders a horizontal 6-step flowchart for every lookup (`COVERED`, `GRACE PERIOD`, `VERIFY`, `NOT COVERED`), with the detailed vertical 1–6 trace collapsed by default (expands via toggle button or by clicking any step box).
  - When an SR has **No Asset** filled in (which commonly auto-triggers `Billable=Y`), `VERIFY` explicitly flags **No Asset on SR**, and Box **6. Final Verdict** displays the matching target-product Asset # (or a multi-asset dropdown) with a one-click **Copy** button.
  - Step links jump straight to the **deepest leaf pages** (`assetdetails.aspx`, `flproductassets.aspx`, `assetagree.aspx`, `4-Point` step details, `Audit Trail`, `Co-Delivery`), automatically collapsing multiple links into dropdown menus.
- **Streamlined Layout**:
  - **Assets & Entitlements** tab placed leftmost and open by default (before **Agreements** and **4-Point & Audit Trail**).
  - **Service Coverage Matrix** and compact small-font **Report Evidence Links** list both start collapsed and expand on demand.
  - Includes one-click **Copy Summary (GCT)**, live loading spinner with elapsed timer, and a built-in **`/help`** user guide.
- **Admin-Only Usage Analytics (`/admin`)**:
  - Restricted strictly to configured Global Handles (`CONTRACT_CHECKER_ADMIN_HANDLES` in `.env`, hidden from non-admins in UI and enforced with HTTP `403` on backend).
  - Tracks per-engineer check counts, unique SRs, timestamps, SR **`Billable=Y` / `N`** badges, verdicts, daily activity trends, filtering, and one-click CSV export (stored persistently in `./data/usage.db` via SQLite WAL without storing passwords).

---

## Architecture

```text
avaya-contract-checker/
├── config/                         # Declarative rules & catalogs (edit without changing Python code)
│   ├── products.json               # 64 Avaya products, Gateway boards & CC systems
│   ├── service_types.json          # 12 Service Types & 4 Delivery Modes
│   └── policy.json                 # Grace Period, Pending window & Agreement capability rules
├── app/
│   ├── main.py                     # FastAPI app, security headers, static UI, /help & /admin routes
│   ├── models.py                   # Typed dataclasses for SR, Agreements, Assets & Check Result
│   ├── usage_store.py              # Thread-safe SQLite usage analytics & CSV export store
│   ├── config_loader.py            # Startup JSON loader
│   ├── api/routes.py               # Auth, catalog, SR/Site load & contract check endpoints
│   ├── auth/
│   │   ├── ntlm_client.py          # Read-only NTLM client, allowlist, per-path lock & session-lock retry
│   │   └── session_store.py        # Thread-safe in-memory session store (RAM only, 30m idle TTL)
│   ├── parsers/                    # Dedicated HTML parsers per report.avaya.com page
│   │   ├── case_details.py         # casedetails.aspx
│   │   ├── site_agreements.py      # flentitlements.aspx & fldrill.aspx
│   │   ├── assets.py               # flassets.aspx, flproductassets.aspx, assetagree.aspx, assetdetails.aspx
│   │   ├── validation_audit.py     # fourpointentitlementvalidation.aspx, audittrail.aspx, flspechand.aspx
│   │   ├── codelivery.py           # LookupTool.aspx & contactcertbp.aspx
│   │   └── html_utils.py           # Stdlib HTML table/field extraction helpers
│   ├── engine/                     # Deterministic rule engine (zero AI)
│   │   ├── orchestrator.py         # End-to-end 6-step SR & Site FL lookup coordinator
│   │   ├── product_matcher.py      # Specific board/SE-code inference & anti-contamination scoring
│   │   ├── term_evaluator.py       # Calendar-month Grace Period, Pending & SLA hours logic
│   │   ├── scope_evaluator.py      # Asset + Agreement capability aggregation & 6-card matrix
│   │   └── billable_diagnostics.py # Billable=Y triage & EOMS/EOSS asset lifecycle checks
│   └── static/                     # Zero-dependency vanilla HTML/CSS/JS frontend
│       ├── index.html
│       ├── app.js
│       ├── admin.html              # Admin-only /admin usage analytics dashboard
│       ├── admin.js
│       ├── styles.css
│       ├── help.html               # Built-in /help user guide
│       └── favicon.svg
├── scripts/
│   ├── gen-cert.sh                 # Self-signed SAN TLS cert generator for intranet IP HTTPS
│   └── deploy-docker.sh            # One-command build, start & health verification
├── tests/
│   └── test_engine_and_parsers.py  # Unit & regression test suite
├── .env.example                    # Admin handle configuration template (copy to .env)
├── Dockerfile
└── compose.yaml
```

---

## Quick Start (Docker + Intranet HTTPS)

### Prerequisites
- Linux host on the corporate network with access to `https://report.avaya.com`
- Host CA bundle containing the internal corporate CA (`/etc/ssl/certs/ca-certificates.crt`, mounted read-only into the container by `compose.yaml`)
- Docker Engine with Compose plugin (`docker compose`)

### 1. Generate a Self-Signed Intranet TLS Certificate

```bash
./scripts/gen-cert.sh ./certs <YOUR_INTRANET_IP>
```

*(If omitted, `gen-cert.sh` automatically detects the primary host IP.)*

### 2. Configure Admin Usage Analytics (Optional)

To grant specific Global Handles access to the `/admin` Usage Analytics dashboard (and reveal the **Usage Stats** header button only for them), create a local `.env` file (gitignored):

```bash
cp .env.example .env
# Edit .env and set CONTRACT_CHECKER_ADMIN_HANDLES=<handle1>,<handle2>
```

### 3. Build and Start the Service

```bash
sudo ./scripts/deploy-docker.sh
```

Or directly via Docker Compose:

```bash
sudo docker compose up -d --build --wait
curl -sk https://127.0.0.1:8443/health
```

Open `https://<YOUR_INTRANET_IP>:8443/` in your browser (accept the self-signed certificate prompt on first visit). The built-in guide is available at `https://<YOUR_INTRANET_IP>:8443/help`.

If your host firewall (`ufw`) is active and colleagues need access over the intranet:

```bash
sudo ufw allow 8443/tcp
```

---

## Configuration & Extensibility

`./config` is mounted read-only into `/app/config`. To add a new product, board, alias, service type, or contract tier rule:

1. Edit `config/products.json`, `config/service_types.json`, or `config/policy.json`.
2. Restart the container to reload configuration (no image rebuild required):

```bash
sudo docker compose restart contract-checker
```

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

The test suite verifies exact calendar-month grace periods, Siebel expiration edge cases, strict URL allowlisting and credential wiping, 4-Point alternate asset and Duplicate Site handling, anti-contamination product/agreement matching, Gateway board and Contact Center inference, Step 2/6 leaf reference links, and English-only runtime copy.

---

## Security & Operational Properties

- **Strictly Read-Only**: Only HTTPS `GET` requests to allowlisted paths under `https://report.avaya.com` (`/siebelreports/`, `/details/`) are permitted. Never modifies SRs, billing flags, overrides, or work logs.
- **No Persistent Credentials**: User passwords exist only in RAM per active session and are immediately cleared on logout or 30-minute idle timeout. Usage analytics (`./data/usage.db`, gitignored) records only non-secret audit metadata (handle, timestamp, SR/FL, product, Billable flag, verdict, latency) — never passwords or session tokens.
- **Concurrency & Reliability**: Supports 30+ concurrent engineers using independent personal sessions (`--limit-concurrency 128`, up to 200 active sessions, ~75 MB idle RSS). Per-endpoint locking and automatic backoff retry protect against `report.avaya.com` ASP.NET per-user report session locks.
- **Disclaimer**: Output reflects system entitlement records on `report.avaya.com` and does not replace reviewing signed legal agreements when contractual disputes arise.

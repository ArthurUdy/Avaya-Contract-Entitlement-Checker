(() => {
  const CAP_LABELS = {
    break_fix: "Break/Fix",
    parts_replacement: "Parts Replacement",
    onsite_support: "On-Site Support",
    password_reset: "Password Reset",
    faq_consultation: "FAQ / Consultation",
    updates_patches: "Updates / Patches",
    upgrades: "Major Upgrades",
    alarm_health: "Alarms / Health Check",
    provisioning_mac: "MAC / Provisioning",
    installation_impl: "Installation / Implementation",
    custom_app_ps: "Custom App / PS",
  };

  const VERDICT_BADGE_TEXT = {
    covered: "COVERED",
    grace_period: "GRACE PERIOD",
    conditional: "VERIFY",
    not_covered: "NOT COVERED",
  };

  const ASSET_MATCH_LABELS = {
    exact_asset: "Exact SR Asset",
    alternate_asset: "Site Product Asset",
    sitewide: "SITEWIDE Agreement",
    site_agreement_only: "Site Agreement Only",
    unentitled_asset: "Unentitled Asset",
    none: "No Asset Found",
  };

  const state = {
    catalogs: null,
    lookupMode: "sr",
    currentSr: null,
    currentSite: null,
    siteCoveredProducts: [],
    selectedProductId: "",
    lastResult: null,
    baseResult: null,
    agreementFilter: "relevant",
    loadingTimer: null,
    loadingStartedAt: 0,
  };

  const $ = (id) => document.getElementById(id);

  function setLoading(active, baseText = "Checking...") {
    if (state.loadingTimer) {
      clearInterval(state.loadingTimer);
      state.loadingTimer = null;
    }
    const el = $("loadingIndicator");
    if (!active) {
      el.hidden = true;
      return;
    }
    state.loadingStartedAt = Date.now();
    $("loadingText").textContent = baseText;
    $("queryStatusText").textContent = "";
    el.hidden = false;
    state.loadingTimer = setInterval(() => {
      const sec = Math.floor((Date.now() - state.loadingStartedAt) / 1000);
      $("loadingText").textContent = sec >= 1 ? `${baseText} (${sec}s)` : baseText;
    }, 1000);
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function dedupeLinks(list) {
    const out = [];
    const seen = new Set();
    for (const item of list || []) {
      if (!item || !item.url || seen.has(item.url)) continue;
      seen.add(item.url);
      out.push({ label: item.label || "Open Page", url: item.url });
    }
    return out;
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.detail || `Request failed (HTTP ${resp.status})`);
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  function showLoginView() {
    $("loginView").hidden = false;
    $("workbenchView").hidden = true;
    $("userBar").hidden = true;
    const adminBtn = $("adminUsageBtn");
    if (adminBtn) adminBtn.hidden = true;
  }

  function showWorkbenchView(user) {
    $("loginView").hidden = true;
    $("workbenchView").hidden = false;
    $("userBar").hidden = false;
    const adminBtn = $("adminUsageBtn");
    if (adminBtn) adminBtn.hidden = !user.is_admin;
    const handle = (user.handle || "").trim();
    const fullName = (user.display_name || "").trim();
    $("userHandleBadge").textContent =
      fullName && fullName.toUpperCase() !== handle.toUpperCase()
        ? `${fullName} (${handle})`
        : handle;
  }

  // ---- Mode Switch (SR vs Site FL) ----
  function setLookupMode(mode) {
    state.lookupMode = mode;
    $("modeSrBtn").classList.toggle("active", mode === "sr");
    $("modeSiteBtn").classList.toggle("active", mode === "site");
    $("srInputGroup").hidden = mode !== "sr";
    $("siteInputGroup").hidden = mode !== "site";
    $("queryError").hidden = true;
    $("instantRecalcBadge").hidden = true;
    updateDefaultBadges();
  }

  // ---- Searchable Fixed Product Dropdown ----
  function renderProductOptions(filterText = "") {
    const list = $("productList");
    const q = filterText.trim().toLowerCase();
    const groups = {};
    const sr = state.lookupMode === "sr" ? state.currentSr : null;

    let html = "";
    if (sr && sr.inferred_product_id === "sr_default") {
      const lbl = `SR Default: ${sr.operational_skill || sr.product || "Unknown"}`;
      if (!q || lbl.toLowerCase().includes(q)) {
        const sel = state.selectedProductId === "sr_default" ? "selected" : "";
        html += `<div class="combo-group-title">SR Default</div>`;
        html += `<div class="combo-item ${sel}" data-id="sr_default"><span>${esc(lbl)}</span><span class="default-tag">SR Default</span></div>`;
      }
    }

    const coveredMap = new Map((state.siteCoveredProducts || []).map((x) => [x.product_id, x]));
    for (const p of state.catalogs.products) {
      const haystack = `${p.label} ${p.category} ${(p.aliases || []).join(" ")}`.toLowerCase();
      if (q && !haystack.includes(q)) continue;
      (groups[p.category] ||= []).push(p);
    }

    for (const [cat, items] of Object.entries(groups)) {
      html += `<div class="combo-group-title">${esc(cat)}</div>`;
      for (const p of items) {
        const sel = state.selectedProductId === p.id ? "selected" : "";
        const isDef = sr && sr.inferred_product_id === p.id;
        const cov = coveredMap.get(p.id);
        const covTag = cov
          ? cov.state === "active"
            ? `<span class="tag tag-active">Active</span>`
            : `<span class="tag tag-grace">Grace</span>`
          : "";
        const aliases = (p.aliases || []).slice(0, 4).join(" / ");
        html += `
          <div class="combo-item ${sel}" data-id="${esc(p.id)}">
            <div>
              <div>${esc(p.label)} ${isDef ? '<span class="default-tag">SR Default</span>' : ""} ${covTag}</div>
              ${aliases ? `<div class="combo-aliases">${esc(aliases)}</div>` : ""}
            </div>
          </div>`;
      }
    }

    if (!html) {
      html = `<div style="padding:12px;color:#64748b;font-size:13px;">No matching product. Try CM, SM, SBC, AEP, G450, or IPO.</div>`;
    }
    list.innerHTML = html;
  }

  function selectProduct(productId) {
    state.selectedProductId = productId;
    const p = state.catalogs.products.find((x) => x.id === productId);
    if (p) {
      $("productTriggerLabel").textContent = p.label;
    } else if (productId === "sr_default" && state.currentSr) {
      $("productTriggerLabel").textContent = `SR Default: ${state.currentSr.operational_skill || state.currentSr.product}`;
    } else {
      $("productTriggerLabel").textContent = "Select product";
    }
    updateDefaultBadges();
    renderSiteCoveredProducts();
    $("productPanel").hidden = true;
  }

  // ---- Site Covered Products Quick Chips ----
  function renderSiteCoveredProducts() {
    const items = state.siteCoveredProducts || [];
    const bar = $("siteProductsBar");
    if (!items.length) {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    $("siteProductsChips").innerHTML = items
      .map((item) => {
        const dot = item.state === "active" ? "●" : "◐";
        const cur = state.selectedProductId === item.product_id ? "current" : "";
        const sub = item.state === "grace_period" ? "Grace" : item.service_hours;
        return `
          <button class="prod-chip ${esc(item.state)} ${cur}" data-pid="${esc(item.product_id)}" type="button" title="${esc(item.label)} · Ends ${esc(item.end_date)}">
            <span>${dot}</span>
            <span>${esc(item.short_label || item.label)}</span>
            <span style="opacity:0.8;">(${esc(sub)})</span>
          </button>`;
      })
      .join("");
  }

  function populateCatalogDropdowns() {
    const stSelect = $("serviceTypeSelect");
    const byCat = {};
    for (const st of state.catalogs.service_types) {
      (byCat[st.category] ||= []).push(st);
    }
    stSelect.innerHTML = Object.entries(byCat)
      .map(
        ([cat, items]) =>
          `<optgroup label="${esc(cat)}">${items
            .map((s) => `<option value="${esc(s.id)}">${esc(s.label)}</option>`)
            .join("")}</optgroup>`
      )
      .join("");

    const dmSelect = $("deliveryModeSelect");
    dmSelect.innerHTML = state.catalogs.delivery_modes
      .map((m) => `<option value="${esc(m.id)}">${esc(m.label)}</option>`)
      .join("");

    updateServiceTypeHelp();
    renderProductOptions("");
  }

  function updateServiceTypeHelp() {
    if (!state.catalogs) return;
    const st = state.catalogs.service_types.find((x) => x.id === $("serviceTypeSelect").value);
    $("serviceTypeHelp").textContent = st ? st.description : "";
  }

  function updateDefaultBadges() {
    const sr = state.lookupMode === "sr" ? state.currentSr : null;
    if (!sr) {
      $("productDefaultTag").hidden = true;
      $("serviceDefaultTag").hidden = true;
      $("modeDefaultTag").hidden = true;
      $("resetDefaultsBtn").hidden = true;
      return;
    }
    const pTag = $("productDefaultTag");
    const sTag = $("serviceDefaultTag");
    const mTag = $("modeDefaultTag");
    pTag.hidden = false;
    sTag.hidden = false;
    mTag.hidden = false;

    const pChanged = state.selectedProductId !== sr.inferred_product_id;
    const sChanged = $("serviceTypeSelect").value !== sr.inferred_service_type_id;
    const mChanged = $("deliveryModeSelect").value !== sr.inferred_delivery_mode;

    pTag.textContent = pChanged ? "Alternate" : "SR Default";
    pTag.classList.toggle("changed", pChanged);
    sTag.textContent = sChanged ? "Modified" : "SR Default";
    sTag.classList.toggle("changed", sChanged);
    mTag.textContent = mChanged ? "Modified" : "SR Default";
    mTag.classList.toggle("changed", mChanged);

    $("resetDefaultsBtn").hidden = !(pChanged || sChanged || mChanged);
  }

  function renderCreditRiskHtml(val) {
    const cr = (val || "N").trim().toUpperCase();
    if (cr === "Y" || cr === "YES") {
      return `<span class="flag-alert">&#9888; CreditRisk=Y</span>`;
    }
    return `CreditRisk=${esc(cr || "N")}`;
  }

  function applySrDefaults(sr) {
    state.currentSr = sr;
    const isCrY = (sr.credit_risk || "").trim().toUpperCase() === "Y";
    $("srStrip").hidden = false;
    $("srStrip").classList.toggle("credit-risk-alert", isCrY);

    const flagsHtml = [
      `Billable=${esc(sr.billable || "N")}`,
      `Override=${esc(sr.override || "N")}`,
      `Co-Del=${esc(sr.co_delivery || "N")}`,
      renderCreditRiskHtml(sr.credit_risk),
    ].join(" &middot; ");

    const items = [
      ["Account", esc(sr.account_name || "—")],
      ["Site (FL)", esc(sr.site_fl || "—")],
      ["Site Address", esc(sr.site_address || sr.site_country || "—")],
      ["Customer Alias Tier", esc(sr.customer_alias_tier || "—")],
      ["SR Product", esc(sr.product || "—")],
      ["Operational Skill", esc(sr.operational_skill || "—")],
      ["Asset / SEID", esc(`${sr.asset_number || "None"}${sr.seid ? " / " + sr.seid : ""}`)],
      ["Agreement #", esc(`${sr.agreement_number || "None"}${sr.agreement_status ? " (" + sr.agreement_status + ")" : ""}`)],
      ["Type / Action", esc(`${sr.sr_type || "—"} / ${sr.service_action || "—"}`)],
      ["Flags", flagsHtml],
    ];
    $("srStripGrid").innerHTML = items
      .map(([k, vHtml]) => `<div><div class="sr-kv-label">${esc(k)}</div><div class="sr-kv-val">${vHtml}</div></div>`)
      .join("");

    selectProduct(sr.inferred_product_id || "sr_default");
    if (sr.inferred_service_type_id) $("serviceTypeSelect").value = sr.inferred_service_type_id;
    if (sr.inferred_delivery_mode) $("deliveryModeSelect").value = sr.inferred_delivery_mode;
    updateServiceTypeHelp();
    updateDefaultBadges();
  }

  function applySiteSummary(siteData) {
    const s = siteData.site || {};
    const st = siteData.site_agreement_stats || {};
    const isCrY = (s.credit_risk || "").trim().toUpperCase() === "Y";
    state.currentSite = s;
    state.siteCoveredProducts = siteData.site_covered_products || [];
    $("srStrip").hidden = false;
    $("srStrip").classList.toggle("credit-risk-alert", isCrY);

    const items = [
      ["Site (FL)", esc(s.site_fl || "—")],
      ["Account", esc(s.account_name || "—")],
      ["Site Address", esc(s.site_address || s.site_country || "—")],
      ["Customer Alias Tier", esc(s.customer_alias_tier || "—")],
      ["Siebel Parent", esc(`${s.parent_id || "None"} ${s.parent_name || ""}`)],
      ["Credit Risk / Status", `${renderCreditRiskHtml(s.credit_risk)} &middot; ${esc(s.site_status || "—")}`],
      ["Site Agreements", esc(`${st.total || 0} total (${st.active || 0} active / ${st.grace_period || 0} grace / ${st.expired || 0} expired)`)],
    ];
    $("srStripGrid").innerHTML = items
      .map(([k, vHtml]) => `<div><div class="sr-kv-label">${esc(k)}</div><div class="sr-kv-val">${vHtml}</div></div>`)
      .join("");
    renderSiteCoveredProducts();
    if (!state.selectedProductId && state.siteCoveredProducts.length) {
      selectProduct(state.siteCoveredProducts[0].product_id);
    }
  }

  // ---- Instant Local Recomputation (same product, different Service Type / Delivery Mode) ----
  function canLocalRecalc() {
    const base = state.baseResult;
    if (!base || !base.capability_map) return false;
    if (base.lookup_type !== state.lookupMode) return false;
    if (state.lookupMode === "sr") {
      const srInput = $("srInput").value.trim().toUpperCase();
      if (!srInput || srInput !== (base.sr_number || "").toUpperCase()) return false;
    } else {
      const flInput = $("siteFlInput").value.trim();
      if (!flInput || flInput !== (base.site_fl || "")) return false;
    }
    return state.selectedProductId === base.selected_product_id;
  }

  function collectLocalVerdictAssetLinks(verdict, capResults, base) {
    if (!["covered", "grace_period", "conditional"].includes(verdict)) return [];
    const links = [];
    const byNum = new Map((base.matched_assets || []).map((a) => [(a.asset_num || "").toLowerCase(), a]));
    for (const c of capResults) {
      if (c && c.asset_url) {
        const a = byNum.get((c.asset_num || "").toLowerCase());
        const desc = a && a.product_desc ? ` (${a.product_desc.slice(0, 26)})` : "";
        links.push({ label: `Asset Details ${c.asset_num || ""}${desc}`.trim(), url: c.asset_url });
      }
    }
    if (!links.length) {
      for (const a of base.matched_assets || []) {
        const hasLive = (a.entitlements || []).some((e) => ["active", "grace_period", "pending_soon"].includes(e.term_state));
        if (hasLive && a.url) {
          const desc = a.product_desc ? ` (${a.product_desc.slice(0, 26)})` : "";
          links.push({ label: `Asset Details ${a.asset_num}${desc}`, url: a.url });
        }
      }
    }
    if (!links.length) {
      const origStep6 = (base.check_steps || []).find((s) => s.step === "6");
      if (origStep6 && origStep6.links && origStep6.links.length) {
        links.push(...origStep6.links);
      }
    }
    return dedupeLinks(links).slice(0, 15);
  }

  function recomputeLocally() {
    if (!canLocalRecalc()) {
      $("instantRecalcBadge").hidden = true;
      return false;
    }
    const base = state.baseResult;
    const svcId = $("serviceTypeSelect").value;
    const modeId = $("deliveryModeSelect").value;
    const svcDef = state.catalogs.service_types.find((x) => x.id === svcId);
    const modeDef = state.catalogs.delivery_modes.find((x) => x.id === modeId);
    if (!svcDef || !modeDef) return false;

    if (svcId === base.selected_service_type_id && modeId === base.selected_delivery_mode) {
      $("instantRecalcBadge").hidden = true;
      renderResult(base, { fromLocal: false });
      return true;
    }

    const reqCaps = [];
    for (const c of [...(svcDef.required_capabilities || []), ...(modeDef.extra_capabilities || [])]) {
      if (!reqCaps.includes(c)) reqCaps.push(c);
    }
    const capMap = base.capability_map || {};
    const capResults = reqCaps.map((c) => capMap[c] || null);
    const states = capResults.map((c) => (c ? c.state : "not_covered"));
    const coveredCaps = capResults.filter((c) => c && ["active", "grace_period", "pending_soon"].includes(c.state));
    const missingCaps = reqCaps
      .filter((cid, i) => !capResults[i] || !["active", "grace_period", "pending_soon"].includes(capResults[i].state))
      .map((cid) => CAP_LABELS[cid] || cid);

    const hoursRank = (h) => {
      const l = (h || "").toLowerCase();
      return l.includes("24x7") ? 3 : l.includes("8x5") ? 2 : l ? 1 : 0;
    };
    const uniqHours = [...new Set(coveredCaps.map((c) => c.service_hours).filter(Boolean))].sort(
      (a, b) => hoursRank(b) - hoursRank(a)
    );
    const bestHours = uniqHours.length ? uniqHours.join(" / ") : "N/A";

    let expDate = "None";
    let graceActive = false;
    const graceNotes = [];
    if (coveredCaps.length) {
      const dates = coveredCaps.map((c) => c.end_date).filter(Boolean).sort();
      expDate = dates[0] || "None";
      for (const c of coveredCaps) {
        if (c.state === "grace_period") {
          graceActive = true;
          graceNotes.push(
            `${c.label || CAP_LABELS[c.capability] || c.capability} expired ${c.end_date} (Grace through ${c.grace_until || ""}).`
          );
        }
      }
    } else {
      const expDates = capResults.map((c) => (c && c.end_date ? c.end_date : "")).filter(Boolean).sort();
      if (expDates.length) expDate = expDates[expDates.length - 1];
    }

    const allActive = states.length > 0 && states.every((s) => s === "active");
    const allActiveOrGrace = states.length > 0 && states.every((s) => s === "active" || s === "grace_period");
    const anyPending = states.some((s) => s === "pending_soon");
    const billableConflict = base.query_mode === "default_sr_product" && (base.sr?.billable || "").toUpperCase() === "Y";
    const srMissingAsset = base.lookup_type === "sr" && !(base.sr?.asset_number || "").trim();
    const prodLabel = base.selected_product_label;

    let verdict, canSupport, verdictTitle, verdictSummary, contractStatus;
    if (allActive) {
      contractStatus = "Active";
      if (billableConflict) {
        verdict = "conditional"; canSupport = "VERIFY";
        if (srMissingAsset) {
          verdictTitle = "Verify (No Asset on SR) — Active Contract Found";
          verdictSummary = `SR has no Asset filled in (often auto-triggers Billable=Y). Active ${bestHours} coverage for ${prodLabel} (expires ${expDate}) — copy a matching Asset # from Step 6 and verify.`;
        } else {
          verdictTitle = "Contract Active — Verify Billable=Y Flag";
          verdictSummary = `Active ${bestHours} coverage for ${prodLabel} (expires ${expDate}), but SR is flagged Billable=Y.`;
        }
      } else if (base.asset_match_level === "site_agreement_only") {
        verdict = "conditional"; canSupport = "VERIFY";
        verdictTitle = srMissingAsset
          ? "Verify (No Asset on SR) — Suspected Site Coverage"
          : "Suspected Coverage — Verify Asset / SEID";
        verdictSummary = srMissingAsset
          ? `SR has no Asset filled in. Active site agreement for ${prodLabel} (${bestHours}), no bound asset confirmed.`
          : `Active site agreement for ${prodLabel} (${bestHours}), no bound asset confirmed.`;
      } else {
        verdict = "covered"; canSupport = "YES";
        verdictTitle = "Covered — Supportable";
        verdictSummary = `Active coverage for ${prodLabel} (${bestHours}, expires ${expDate}) covering ${svcDef.label} / ${modeDef.label}.`;
      }
    } else if (allActiveOrGrace && graceActive) {
      verdict = "grace_period"; canSupport = "GRACE_PERIOD";
      contractStatus = "Grace Period (<= 2 mo)";
      verdictTitle = "Grace Period — Supportable (<= 2 Months Expired)";
      verdictSummary = graceNotes.join(" ") + " Supportable under 2-month grace period; advise renewal.";
    } else if (anyPending && !missingCaps.length) {
      verdict = "conditional"; canSupport = "VERIFY";
      contractStatus = "Pending (< 30d)";
      verdictTitle = srMissingAsset && billableConflict
        ? "Verify (No Asset on SR) — Pending Agreement (< 30 Days)"
        : "Pending Agreement (< 30 Days) — Verify";
      verdictSummary = `Pending agreement starts within 30 days for ${prodLabel}.`;
    } else {
      verdict = "not_covered"; canSupport = "NO";
      contractStatus = capResults.some((c) => c && c.state === "expired") ? "Expired" : "None";
      if (svcDef.typically_out_of_scope_on_standard_maint) {
        verdictTitle = "Out of Standard Scope (Typically Billable)";
        verdictSummary = `${svcDef.label} is outside standard maintenance (missing: ${missingCaps.join(", ")}).`;
      } else if (capResults.some((c) => c && (c.state === "active" || c.state === "grace_period"))) {
        verdictTitle = "Not Covered — Service / Delivery Excluded";
        verdictSummary = `Active contract exists, but excludes: ${missingCaps.join(", ")}.`;
      } else if (capResults.some((c) => c && c.state === "expired")) {
        verdictTitle = "Not Covered — Expired (> 2-Month Grace)";
        verdictSummary = `Expired on ${expDate}, past 2-month grace period.`;
      } else {
        verdictTitle = "Not Covered — No Contract Found";
        verdictSummary = `No active or grace-period contract for ${prodLabel} (${svcDef.label} / ${modeDef.label}).`;
      }
    }

    const capDesc = reqCaps.map((cid, i) => {
      const c = capResults[i];
      const lbl = CAP_LABELS[cid] || cid;
      if (c && c.state === "active") return `${lbl}: Active (${c.service_hours || "N/A"})`;
      if (c && c.state === "grace_period") return `${lbl}: Grace (${c.service_hours || "N/A"}, until ${c.grace_until || ""})`;
      if (c && c.state === "pending_soon") return `${lbl}: Pending`;
      return `${lbl}: Not Covered`;
    });

    const step4Links = dedupeLinks(
      reqCaps
        .map((cid, i) => {
          const c = capResults[i];
          if (!c || !c.asset_url) return null;
          return { label: `Asset ${c.asset_num || ""} (${CAP_LABELS[cid] || cid})`.trim(), url: c.asset_url };
        })
        .filter(Boolean)
    );
    const step6Links = collectLocalVerdictAssetLinks(verdict, capResults, base);

    const newSteps = (base.check_steps || []).map((s) => ({ ...s }));
    const s4 = newSteps.find((s) => s.step === "4");
    if (s4) {
      s4.status = allActive ? "pass" : allActiveOrGrace || anyPending ? "warn" : "fail";
      s4.summary = `${capDesc.join("; ")}.`;
      s4.links = step4Links;
      s4.link = step4Links[0]?.url || "";
    }
    const s6 = newSteps.find((s) => s.step === "6");
    if (s6) {
      s6.status = { covered: "pass", grace_period: "warn", conditional: "warn", not_covered: "fail" }[verdict] || "info";
      s6.title = `Final Verdict: ${verdictTitle}`;
      s6.summary = verdictSummary;
      s6.links = step6Links;
      s6.link = step6Links[0]?.url || "";
    }

    const derived = {
      ...base,
      selected_service_type_id: svcDef.id,
      selected_service_type_label: svcDef.label,
      selected_delivery_mode: modeDef.id,
      verdict,
      verdict_title: verdictTitle,
      verdict_summary: verdictSummary,
      can_support: canSupport,
      best_service_hours: bestHours,
      contract_status: contractStatus,
      expiration_date: expDate,
      grace_period_active: graceActive,
      grace_period_note: graceNotes.join(" "),
      check_steps: newSteps,
    };

    $("instantRecalcBadge").hidden = false;
    $("queryStatusText").textContent = `Recalculated: ${svcDef.label} / ${modeDef.label}`;
    renderResult(derived, { fromLocal: true });
    return true;
  }

  // ---- Copy Standardized Summary ----
  function buildCopyText() {
    const res = state.lastResult;
    if (!res) return "";
    const topAg =
      (res.matched_agreements || []).find((a) => ["active", "grace_period", "pending_soon"].includes(a.term_state)) ||
      (res.matched_agreements || [])[0];
    const agLine = topAg
      ? `${topAg.agree_num} (${topAg.agree_name}, Contract ${topAg.contract_num || "N/A"} / Line ${topAg.contract_line_num || "N/A"}, ${topAg.agree_status}, ${topAg.start_date} ~ ${topAg.end_date}, ${topAg.service_hours || "N/A"})`
      : "None";
    const targetLabel =
      res.lookup_type === "site"
        ? `Site FL ${res.site_fl}`
        : `SR ${res.sr_number} (FL ${res.site_fl || res.sr?.site_fl || "N/A"})`;
    const modeObj = state.catalogs?.delivery_modes?.find((m) => m.id === res.selected_delivery_mode);
    const step6 = (res.check_steps || []).find((s) => s.step === "6");
    const assetLinks = (step6?.links || []).slice(0, 3);
    const links = dedupeLinks([...assetLinks, ...(res.evidence_links || [])])
      .slice(0, 5)
      .map((l) => `- ${l.label}: ${l.url}`)
      .join("\n");

    const lines = [
      `[Contract & Entitlement Check]`,
      `Target: ${targetLabel} | Account: ${res.sr?.account_name || "N/A"}`,
      `Product: ${res.selected_product_label} (${res.query_mode})`,
      `Request: ${res.selected_service_type_label} | Mode: ${modeObj ? modeObj.label : res.selected_delivery_mode}`,
      `Verdict: ${VERDICT_BADGE_TEXT[res.verdict] || res.can_support} — ${res.verdict_title}`,
      `Agreement: ${agLine}`,
      `Hours: ${res.best_service_hours || "N/A"} | Expiration: ${res.expiration_date || "None"} | Asset Match: ${ASSET_MATCH_LABELS[res.asset_match_level] || res.asset_match_level}`,
    ];
    if (res.grace_period_active && res.grace_period_note) lines.push(`Grace Period: ${res.grace_period_note}`);
    if (res.co_delivery?.is_codelivery) {
      lines.push(`Co-Delivery: Y | Partner: ${(res.co_delivery.fulfilled_by_names || []).join(", ") || "See Report"} | Contact Cert: ${res.co_delivery.reported_by_has_cert || "N/A"}`);
    }
    if (res.sr?.billable === "Y") {
      lines.push(`Billable=Y (Override=${res.sr.override || "N"}) | 4-Point Step 0: ${res.four_point?.step0_entitled || "N/A"}`);
    }
    if (res.warnings?.length) lines.push(`Warnings: ${res.warnings.slice(0, 3).join(" | ")}`);
    lines.push(`References (${res.checked_at}):\n${links}`);
    return lines.join("\n");
  }

  async function copyToClipboard(text, btn) {
    const orig = btn.textContent;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      btn.textContent = "✓ Copied";
      setTimeout(() => { btn.textContent = orig; }, 1600);
    } catch {
      btn.textContent = "Copy Failed";
      setTimeout(() => { btn.textContent = orig; }, 1600);
    }
  }

  // ---- Collapsible Sections & Tabs ----
  function setStepsExpanded(expanded) {
    $("stepsCollapseBody").hidden = !expanded;
    const btn = $("stepsToggleBtn");
    btn.setAttribute("aria-expanded", expanded ? "true" : "false");
    const n = (state.lastResult?.check_steps || []).length || 6;
    $("stepsToggleLabel").textContent = expanded ? "Hide Step Details" : `Show Step Details (${n})`;
  }

  function setMatrixExpanded(expanded) {
    $("matrixCollapseBody").hidden = !expanded;
    $("matrixHeader").classList.toggle("expanded", expanded);
    const btn = $("matrixToggleBtn");
    btn.setAttribute("aria-expanded", expanded ? "true" : "false");
    $("matrixToggleLabel").textContent = expanded ? "Hide Matrix" : "Show Matrix";
  }

  function setEvidenceExpanded(expanded) {
    $("evidenceCollapseBody").hidden = !expanded;
    $("evidenceHeader").classList.toggle("expanded", expanded);
    const btn = $("evidenceToggleBtn");
    btn.setAttribute("aria-expanded", expanded ? "true" : "false");
    $("evidenceToggleLabel").textContent = expanded ? "Hide Links" : "Show Links";
  }

  function setActiveDetailTab(tabName) {
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === tabName));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  }

  function getRecommendedAssetsForCopy(res) {
    if (res.lookup_type !== "sr") return [];
    if ((res.sr?.asset_number || "").trim()) return [];
    if (Array.isArray(res.recommended_assets) && res.recommended_assets.length) {
      return res.recommended_assets;
    }
    const fallback = [];
    const seen = new Set();
    for (const a of res.matched_assets || []) {
      const num = (a.asset_num || "").trim();
      if (!num || seen.has(num.toLowerCase())) continue;
      const hasLive = (a.entitlements || []).some((e) =>
        ["active", "grace_period", "pending_soon"].includes(e.term_state)
      );
      if (hasLive) {
        seen.add(num.toLowerCase());
        fallback.push({ asset_num: num, product_desc: a.product_desc || a.operational_skill || "", url: a.url || "" });
      }
    }
    return fallback;
  }

  // ---- Result Rendering ----
  function stateTag(st) {
    const map = {
      active: ["Active", "tag-active"],
      grace_period: ["Grace Period", "tag-grace"],
      pending_soon: ["Pending", "tag-pending"],
      expired: ["Expired", "tag-expired"],
      cancelled: ["Cancelled", "tag-cancelled"],
      not_covered: ["Not Covered", "tag-none"],
    };
    const [txt, cls] = map[st] || [st || "Unknown", "tag-none"];
    return `<span class="tag ${cls}">${esc(txt)}</span>`;
  }

  function renderStepLinks(step) {
    const isStep6 = String(step.step) === "6";
    const raw = Array.isArray(step.links) && step.links.length
      ? step.links
      : step.link
      ? [{ label: isStep6 ? "Asset Details" : "Open Page", url: step.link }]
      : [];
    const links = dedupeLinks(raw);
    if (!links.length) return "";

    const accentCls = isStep6 ? " accent" : "";
    if (links.length === 1) {
      const l = links[0];
      return `<a class="step-ref-pill${accentCls}" href="${esc(l.url)}" target="_blank" rel="noopener" title="${esc(l.label)}">&#8599; ${esc(l.label)}</a>`;
    }

    const triggerLabel = isStep6 ? `Asset Details (${links.length})` : `References (${links.length})`;
    const itemsHtml = links
      .map(
        (l) =>
          `<a class="ref-item" href="${esc(l.url)}" target="_blank" rel="noopener" title="${esc(l.label)}">&#8599; ${esc(l.label)}</a>`
      )
      .join("");
    return `
      <details class="ref-menu${accentCls}">
        <summary class="ref-trigger">${esc(triggerLabel)} &#9662;</summary>
        <div class="ref-panel">${itemsHtml}</div>
      </details>`;
  }

  function renderAgreementsTable() {
    const res = state.lastResult;
    if (!res) return;
    const rows = res.matched_agreements || [];
    const filtered =
      state.agreementFilter === "relevant"
        ? rows.filter((a) => ["active", "grace_period", "pending_soon"].includes(a.term_state))
        : rows;

    const tbody = $("agreementsTbody");
    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;color:#64748b;padding:18px;">No agreements in this filter. Switch to "All Matched" to view expired/cancelled rows.</td></tr>`;
      return;
    }

    tbody.innerHTML = filtered
      .map((a) => {
        const graceSub =
          a.term_state === "grace_period"
            ? `<div style="font-size:11px;color:#8a4b00;">Expired ${a.days_expired}d ago · Grace to ${esc(a.grace_until)}</div>`
            : "";
        const entTypeWarn =
          (a.entitlement_type || "").toUpperCase() === "NO ASSETS NOT SITEWIDE"
            ? `<span class="tag tag-expired">NO ASSETS</span>`
            : esc(a.entitlement_type || "—");
        return `
          <tr>
            <td>${stateTag(a.term_state)}${graceSub}</td>
            <td>${a.agree_url ? `<a href="${esc(a.agree_url)}" target="_blank" rel="noopener">${esc(a.agree_num)}</a>` : esc(a.agree_num)}</td>
            <td>${esc(a.contract_num || "—")}<br/><span class="muted">Line ${esc(a.contract_line_num || "—")}</span></td>
            <td><strong>${esc(a.agree_name)}</strong><div class="muted">${esc(a.match_reason || "")}</div></td>
            <td style="white-space:nowrap;">${esc(a.start_date || "—")} ~<br/><strong>${esc(a.end_date || "—")}</strong></td>
            <td style="white-space:nowrap;"><strong>${esc(a.service_hours || "—")}</strong></td>
            <td>${entTypeWarn}</td>
            <td>${a.co_delivery === "Y" ? '<span class="tag tag-pending">Co-Del Y</span>' : "N"}<div class="muted">${esc(a.fulfilled_by_name || "")}</div></td>
            <td>${esc(a.svc_mat_desc || "—")}</td>
          </tr>`;
      })
      .join("");
  }

  function renderAssetsTab(res) {
    const assets = res.matched_assets || [];
    const el = $("assetsContainer");
    if (!assets.length) {
      el.innerHTML = `<div class="muted" style="padding:12px;">No specific asset inspected for this product (unlinked, sitewide agreement, or not registered).</div>`;
      return;
    }
    el.innerHTML = assets
      .map((a) => {
        const ents = (a.entitlements || []).filter((e) =>
          ["active", "grace_period", "pending_soon"].includes(e.term_state)
        );
        const shownEnts = ents.length ? ents : (a.entitlements || []).slice(0, 12);
        const rowsHtml = shownEnts.length
          ? shownEnts
              .map(
                (e) => `
                <tr>
                  <td>${stateTag(e.term_state)}</td>
                  <td><strong>${esc(e.entitlement_name)}</strong></td>
                  <td>${esc(e.agreement_name)}</td>
                  <td>${esc(e.entitlement_type)}</td>
                  <td><strong>${esc(e.service_hours)}</strong></td>
                  <td>${esc(e.start_date)} ~ ${esc(e.end_date)}</td>
                </tr>`
              )
              .join("")
          : `<tr><td colspan="6" class="muted">No entitlement rows on this asset.</td></tr>`;

        const lifecycleBadges = [];
        if (a.sales_status) lifecycleBadges.push(`Sales: ${a.sales_status}`);
        if (a.eoms_hw_date) lifecycleBadges.push(`HW EOMS: ${a.eoms_hw_date}`);
        if (a.eoms_sw_date) lifecycleBadges.push(`SW EOMS: ${a.eoms_sw_date}`);
        if (a.actual_eoss_date) lifecycleBadges.push(`EOSS: ${a.actual_eoss_date}`);
        const lifecycleLine = lifecycleBadges.length
          ? `<div class="muted" style="margin-bottom:6px;">Lifecycle (from Asset Details): ${esc(lifecycleBadges.join(" · "))}</div>`
          : "";

        return `
          <div class="asset-box">
            <div class="asset-head">
              <div class="asset-title">
                Asset <a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.asset_num)}</a>
                · ${esc(a.product_desc || "Unknown Product")}
              </div>
              <div class="muted">
                OpSkill: ${esc(a.operational_skill || "—")} · SE Code: ${esc(a.se_code || "—")} · SEID: ${esc(a.seid || "None")} · Status: ${esc(a.asset_status || "—")}
              </div>
            </div>
            ${lifecycleLine}
            <div class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr><th>Status</th><th>Entitlement</th><th>Agreement</th><th>Type</th><th>Hours</th><th>Term</th></tr>
                </thead>
                <tbody>${rowsHtml}</tbody>
              </table>
            </div>
          </div>`;
      })
      .join("");
  }

  function renderValidationTab(res) {
    const el = $("validationContainer");
    let html = "";
    const fp = res.four_point || {};
    if (fp.available && fp.steps && fp.steps.length) {
      html += `<h4>4-Point Entitlement Validation (Break/Fix Reference)</h4>
        <div class="table-wrap" style="margin-bottom:16px;">
          <table class="data-table">
            <thead><tr><th>Step</th><th>Check</th><th>Y/N</th><th>Explanation</th></tr></thead>
            <tbody>
              ${fp.steps
                .map(
                  (s) => `<tr><td>${esc(s.step)}</td><td>${esc(s.description)}</td><td><strong>${esc(s.result)}</strong></td><td>${esc(s.explanation)}${s.links && s.links.length ? ` <a href="${esc(s.links[0])}" target="_blank" rel="noopener">&#8599; Details</a>` : ""}</td></tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>`;
    } else {
      html += `<p class="muted">No 4-Point validation triggered (active SR or Site FL mode).</p>`;
    }

    const audits = res.audit_trail || [];
    if (audits.length) {
      html += `<h4>Parent SR Audit Trail (Billing / Entitlement Fields)</h4>
        <div class="table-wrap" style="margin-bottom:16px;">
          <table class="data-table">
            <thead><tr><th>Timestamp</th><th>User</th><th>Field</th><th>Old &rarr; New</th><th>Source</th></tr></thead>
            <tbody>
              ${audits
                .map(
                  (a) => `<tr><td>${esc(a.created)}</td><td>${esc(a.user_login)}</td><td><code>${esc(a.object_name)}</code></td><td>${esc(a.old_value || "(empty)")} &rarr; <strong>${esc(a.new_value || "(empty)")}</strong></td><td>${esc(a.audit_src)}</td></tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>`;
    }

    const notes = res.special_handling_notes || [];
    if (notes.length) {
      html += `<h4>Special Handling Notes</h4>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Critical</th><th>Subject</th><th>Note</th><th>Expires</th></tr></thead>
            <tbody>
              ${notes
                .map(
                  (n) => `<tr><td>${n.critical === "Y" ? '<span class="tag tag-expired">Critical</span>' : "N"}</td><td><strong>${esc(n.subject)}</strong></td><td>${esc(n.note)}</td><td>${esc(n.expiration_date || "—")}</td></tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>`;
    }
    el.innerHTML = html;
  }

  function renderResult(res, opts = {}) {
    const { fromLocal = false } = opts;
    state.lastResult = res;
    if (!fromLocal) {
      state.baseResult = res;
      $("instantRecalcBadge").hidden = true;
    }

    if (res.site_covered_products) {
      state.siteCoveredProducts = res.site_covered_products;
    }
    if (res.lookup_type === "site") {
      setLookupMode("site");
      $("siteFlInput").value = res.site_fl || "";
      applySiteSummary({
        site: {
          site_fl: res.site_fl,
          account_name: res.sr?.account_name || "",
          site_address: res.sr?.site_address || "",
          site_country: res.sr?.site_country || "",
          customer_alias_tier: res.sr?.customer_alias_tier || "",
          parent_id: res.sr?.parent_id || "",
          parent_name: res.sr?.parent_name || "",
          credit_risk: res.sr?.credit_risk || "N",
          site_status: "Active",
        },
        site_agreement_stats: res.site_agreement_stats || {},
        site_covered_products: state.siteCoveredProducts,
      });
    } else if (res.sr) {
      setLookupMode("sr");
      $("srInput").value = res.sr.sr_number || "";
      applySrDefaults(res.sr);
    }

    selectProduct(res.selected_product_id);
    $("serviceTypeSelect").value = res.selected_service_type_id;
    $("deliveryModeSelect").value = res.selected_delivery_mode;
    updateServiceTypeHelp();
    updateDefaultBadges();
    renderSiteCoveredProducts();

    $("resultArea").hidden = false;

    const srMissingAsset = res.lookup_type === "sr" && !(res.sr?.asset_number || "").trim();
    const banner = $("verdictBanner");
    banner.className = `verdict-banner ${res.verdict}`;
    const baseBadge = VERDICT_BADGE_TEXT[res.verdict] || res.can_support;
    $("verdictBadge").textContent =
      res.verdict === "conditional" && srMissingAsset ? `${baseBadge} · NO ASSET` : baseBadge;
    $("verdictTitle").textContent = res.verdict_title;
    $("verdictSummary").textContent = res.verdict_summary;
    const modeLabel =
      res.lookup_type === "site"
        ? `Site FL ${res.site_fl}: ${res.selected_product_label}`
        : res.query_mode === "alternate_product"
        ? `Alternate Product: ${res.selected_product_label}`
        : `SR Default: ${res.selected_product_label}`;
    $("verdictMeta").textContent = `${modeLabel} · ${res.selected_service_type_label} · Checked ${res.checked_at}`;

    // KPI Cards
    $("kpiStatus").textContent = res.contract_status;
    const st = res.site_agreement_stats || {};
    $("kpiSiteStats").textContent = `Site: ${st.active || 0} active / ${st.grace_period || 0} grace / ${st.expired || 0} expired (${st.total || 0} total)`;

    $("kpiExpiration").textContent = res.expiration_date || "None";
    $("kpiGraceNote").textContent = res.grace_period_active
      ? res.grace_period_note
      : "Grace policy: <= 2 calendar months after expiry";

    $("kpiHours").textContent = res.best_service_hours || "N/A";
    $("kpiHoursNote").textContent = res.service_hours_note || "";

    $("kpiAssetMatch").textContent = ASSET_MATCH_LABELS[res.asset_match_level] || res.asset_match_level;
    const cd = res.co_delivery || {};
    $("kpiCoDelivery").textContent = cd.is_codelivery
      ? `Co-Delivery: Y (${(cd.fulfilled_by_names || []).join(", ") || "See link"})`
      : "Co-Delivery: N";

    // Visual Query Flow Track + Collapsible 6-Step Trace
    const steps = res.check_steps || [];
    const recAssets = getRecommendedAssetsForCopy(res);
    const stepStatusLabel = { pass: "PASS", warn: "CHECK", fail: "MISS", info: "INFO" };
    const stepShortTitles = {
      "1": res.lookup_type === "site" ? "1. Read Site FL" : "1. Read SR",
      "2": "2. Product & Asset",
      "3": "3. Site Contracts",
      "4": "4. Scope & SLA",
      "5": "5. Cross-Checks",
      "6": "6. Final Verdict",
    };
    const flowHtml = [];
    steps.forEach((s, idx) => {
      const stKey = s.status || "info";
      const icon = stKey === "pass" ? "✓" : stKey === "warn" ? "!" : stKey === "fail" ? "✕" : "i";
      const isStep6WithAssets = String(s.step) === "6" && recAssets.length > 0;
      let assetCopyHtml = "";
      if (isStep6WithAssets) {
        if (recAssets.length === 1) {
          const a = recAssets[0];
          const tip = a.product_desc ? `${a.asset_num} · ${a.product_desc}` : a.asset_num;
          assetCopyHtml = `
            <div class="flow-asset-box" data-no-jump="1">
              <span class="flow-asset-num" title="${esc(tip)}">${esc(a.asset_num)}</span>
              <button class="flow-copy-btn" type="button" data-copy-asset="${esc(a.asset_num)}" title="Copy Asset Number">Copy</button>
            </div>`;
        } else {
          const optsHtml = recAssets
            .map((a) => {
              const desc = a.product_desc ? ` · ${a.product_desc.slice(0, 22)}` : "";
              return `<option value="${esc(a.asset_num)}">${esc(a.asset_num + desc)}</option>`;
            })
            .join("");
          assetCopyHtml = `
            <div class="flow-asset-box" data-no-jump="1">
              <select class="flow-asset-select" aria-label="Matched target product assets">${optsHtml}</select>
              <button class="flow-copy-btn" type="button" data-copy-select="1" title="Copy selected Asset Number">Copy</button>
            </div>`;
        }
      }
      flowHtml.push(`
        <div class="flow-node ${esc(stKey)}${isStep6WithAssets ? " has-asset-copy" : ""}" data-step="${esc(s.step)}" title="Click to expand Step ${esc(s.step)} details">
          <div class="flow-node-top">
            <span class="flow-node-badge">${icon}</span>
            <span class="tag ${stKey === "pass" ? "tag-active" : stKey === "warn" ? "tag-grace" : stKey === "fail" ? "tag-expired" : "tag-none"}">${esc(stepStatusLabel[stKey] || "INFO")}</span>
          </div>
          <div class="flow-node-title">${esc(stepShortTitles[s.step] || `Step ${s.step}`)}</div>
          <div class="flow-node-sub">${esc((s.title || "").replace(/^Final Verdict:\s*/i, ""))}</div>
          ${assetCopyHtml}
        </div>`);
      if (idx < steps.length - 1) flowHtml.push(`<div class="flow-arrow" aria-hidden="true">&#10140;</div>`);
    });
    $("flowTrack").innerHTML = flowHtml.join("");
    $("flowTrack").querySelectorAll(".flow-asset-box").forEach((box) => {
      box.addEventListener("click", (e) => e.stopPropagation());
    });
    $("flowTrack").querySelectorAll(".flow-copy-btn").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        let val = btn.dataset.copyAsset || "";
        if (!val && btn.dataset.copySelect) {
          const sel = btn.closest(".flow-asset-box")?.querySelector(".flow-asset-select");
          val = sel ? sel.value : "";
        }
        if (val) copyToClipboard(val, btn);
      });
    });
    $("flowTrack").querySelectorAll(".flow-node").forEach((node) => {
      node.addEventListener("click", () => {
        setStepsExpanded(true);
        const target = $("checkStepsList").querySelector(`.step-row[data-step="${node.dataset.step}"]`);
        if (!target) return;
        $("checkStepsList").querySelectorAll(".step-row.highlight").forEach((el) => el.classList.remove("highlight"));
        target.classList.add("highlight");
        target.scrollIntoView({ behavior: "smooth", block: "nearest" });
      });
    });

    $("checkStepsList").innerHTML = steps
      .map(
        (s) => `
          <li class="step-row ${esc(s.status || "info")}" data-step="${esc(s.step)}">
            <div class="step-num">${esc(s.step)}</div>
            <div class="step-content">
              <div class="step-title-line">
                <span>${esc(s.title)}</span>
                <span class="step-title-actions">
                  <span class="tag ${s.status === "pass" ? "tag-active" : s.status === "warn" ? "tag-grace" : s.status === "fail" ? "tag-expired" : "tag-none"}">${esc(stepStatusLabel[s.status] || "INFO")}</span>
                  ${renderStepLinks(s)}
                </span>
              </div>
              <div class="step-summary">${esc(s.summary)}</div>
            </div>
          </li>`
      )
      .join("");

    // Keep only one reference dropdown open at a time
    $("checkStepsList").querySelectorAll(".ref-menu").forEach((det) => {
      det.addEventListener("toggle", () => {
        if (!det.open) return;
        $("checkStepsList").querySelectorAll(".ref-menu[open]").forEach((other) => {
          if (other !== det) other.open = false;
        });
      });
    });

    if (!fromLocal) {
      setStepsExpanded(false);
    } else {
      const expanded = !$("stepsCollapseBody").hidden;
      setStepsExpanded(expanded);
    }

    // Scope Matrix (collapsed by default on new lookups)
    const matrix = res.scope_matrix || {};
    $("scopeMatrixGrid").innerHTML = Object.values(matrix)
      .map(
        (m) => `
          <div class="matrix-item ${esc(m.state)}">
            <div class="matrix-top">
              <span>${esc(m.label)}</span>
              ${stateTag(m.state)}
            </div>
            <div class="matrix-meta">
              ${
                m.state !== "not_covered"
                  ? `Hours: <strong>${esc(m.service_hours)}</strong> · Ends: ${esc(m.end_date || "—")}${m.grace_until ? ` (Grace to ${esc(m.grace_until)})` : ""}<br/>Source: ${esc(m.source)}`
                  : "Not covered under matched assets/agreements."
              }
            </div>
          </div>`
      )
      .join("");
    if (!fromLocal) setMatrixExpanded(false);

    // Diagnostics / Risk Alerts Card (only label Billable=Y when SR is actually flagged Billable=Y)
    const diag = res.billable_diagnosis || {};
    if (diag.shown && diag.causes && diag.causes.length) {
      $("diagCard").hidden = false;
      const isBillableY = (diag.sr_billable_flag || res.sr?.billable || "").toUpperCase() === "Y";
      $("diagTitle").textContent = isBillableY ? "Billable=Y Root-Cause Diagnostics" : "Risk Alerts";
      const trustMeta = isBillableY
        ? ({
            low_likely_false_positive: ["Likely False Positive", "tag-active"],
            medium_needs_verify: ["Needs Verification", "tag-grace"],
            high_likely_genuine: ["Likely Genuine", "tag-expired"],
          }[diag.flag_trustworthiness] || ["Diagnostics", "tag-none"])
        : ["Risk Alerts", "tag-pending"];
      const badge = $("diagTrustBadge");
      badge.textContent = trustMeta[0];
      badge.className = `tag ${trustMeta[1]}`;
      $("diagSummary").textContent = diag.summary || "";
      $("diagSummary").hidden = !isBillableY && !diag.summary;
      const relLabel = {
        false_positive: ["Possible Coverage", "tag-active"],
        verify: ["Risk / Verify", "tag-grace"],
        genuine: ["Out of Scope / Uncovered", "tag-expired"],
      };
      $("diagCausesList").innerHTML = diag.causes
        .map((c) => {
          const [rl, rc] = relLabel[c.reliability] || [c.reliability, "tag-none"];
          return `
            <div class="diag-item ${esc(c.reliability)}">
              <div class="diag-item-head">
                <span>${esc(c.title)}</span>
                <span class="tag ${rc}">${esc(rl)}</span>
              </div>
              <div class="diag-item-body">${esc(c.detail)}</div>
            </div>`;
        })
        .join("");
      const hasDup = diag.causes.some((c) => c.code === "false_positive_duplicate_site");
      $("diagQuickJump").hidden = !hasDup;
    } else {
      $("diagCard").hidden = true;
    }

    // Reasons, Warnings, Next Actions
    const reasons = res.reasons || [];
    $("reasonsList").innerHTML = reasons.length
      ? reasons.map((r) => `<li>${esc(r)}</li>`).join("")
      : `<li class="muted">Summary shown in the 6-step verification trace above.</li>`;

    const actions = res.next_actions || [];
    $("nextActionsHeading").hidden = !actions.length;
    $("nextActionsList").innerHTML = actions.map((a) => `<li>${esc(a)}</li>`).join("");

    const warnings = res.warnings || [];
    $("warningsList").innerHTML = warnings.length
      ? warnings.map((w) => `<li>${esc(w)}</li>`).join("")
      : `<li style="color:#145a32;">No active warnings (lifecycle, credit risk, or SLA hours).</li>`;

    if (cd.is_codelivery) {
      $("coDeliveryBox").hidden = false;
      $("coDeliveryBox").innerHTML = `
        <strong>Co-Delivery:</strong>
        Partner: ${esc((cd.fulfilled_by_names || []).join(", ") || "See link")} ·
        Contact Cert: ${esc(cd.reported_by_has_cert || "N/A")}
        ${cd.notes && cd.notes.length ? `<div style="margin-top:4px;">${esc(cd.notes.join(" "))}</div>` : ""}
      `;
    } else {
      $("coDeliveryBox").hidden = true;
    }

    $("tabAgreeCount").textContent = String((res.matched_agreements || []).length);
    $("tabAssetCount").textContent = String((res.matched_assets || []).length);
    const hasRel = (res.matched_agreements || []).some((a) =>
      ["active", "grace_period", "pending_soon"].includes(a.term_state)
    );
    state.agreementFilter = hasRel ? "relevant" : "all";
    document.querySelectorAll(".filter-bar .chip").forEach((c) => {
      c.classList.toggle("active", c.dataset.filter === state.agreementFilter);
    });
    renderAgreementsTable();
    renderAssetsTab(res);
    renderValidationTab(res);
    if (!fromLocal) setActiveDetailTab("assets");

    const evLinks = res.evidence_links || [];
    $("evidenceCount").textContent = String(evLinks.length);
    $("evidenceLinks").innerHTML = evLinks.length
      ? evLinks
          .map((l) => `<li><a href="${esc(l.url)}" target="_blank" rel="noopener">${esc(l.label)}</a></li>`)
          .join("")
      : `<li class="muted">No Report links available.</li>`;
    if (!fromLocal) setEvidenceExpanded(false);
  }

  // ---- Event Handlers ----
  async function loadCatalogsAndShow(user) {
    state.catalogs = await apiFetch("/api/catalogs");
    populateCatalogDropdowns();
    showWorkbenchView(user);
  }

  $("loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("loginError").hidden = true;
    const btn = $("loginSubmitBtn");
    btn.disabled = true;
    btn.textContent = "Verifying...";
    try {
      const user = await apiFetch("/api/login", {
        method: "POST",
        body: JSON.stringify({
          username: $("usernameInput").value.trim(),
          password: $("passwordInput").value,
        }),
      });
      $("passwordInput").value = "";
      await loadCatalogsAndShow(user);
      await maybeRunUrlLookup();
    } catch (err) {
      $("loginError").textContent = err.message;
      $("loginError").hidden = false;
    } finally {
      btn.disabled = false;
      btn.textContent = "Sign In";
    }
  });

  $("logoutBtn").addEventListener("click", async () => {
    await apiFetch("/api/logout", { method: "POST" }).catch(() => {});
    state.currentSr = null;
    state.currentSite = null;
    state.siteCoveredProducts = [];
    state.lastResult = null;
    state.baseResult = null;
    $("resultArea").hidden = true;
    $("srStrip").hidden = true;
    $("siteProductsBar").hidden = true;
    showLoginView();
  });

  $("modeSrBtn").addEventListener("click", () => setLookupMode("sr"));
  $("modeSiteBtn").addEventListener("click", () => setLookupMode("site"));
  $("jumpSiteModeBtn").addEventListener("click", () => {
    setLookupMode("site");
    $("siteFlInput").focus();
    $("siteFlInput").scrollIntoView({ behavior: "smooth", block: "center" });
  });

  $("productTrigger").addEventListener("click", () => {
    const panel = $("productPanel");
    panel.hidden = !panel.hidden;
    if (!panel.hidden) {
      $("productSearch").value = "";
      renderProductOptions("");
      $("productSearch").focus();
    }
  });
  $("productSearch").addEventListener("input", (e) => renderProductOptions(e.target.value));
  $("productList").addEventListener("click", (e) => {
    const item = e.target.closest(".combo-item");
    if (!item) return;
    selectProduct(item.dataset.id);
    $("instantRecalcBadge").hidden = true;
  });

  document.addEventListener("click", (e) => {
    if (!$("productCombo").contains(e.target)) $("productPanel").hidden = true;
    document.querySelectorAll(".ref-menu[open]").forEach((det) => {
      if (!det.contains(e.target)) det.open = false;
    });
  });

  $("siteProductsChips").addEventListener("click", (e) => {
    const chip = e.target.closest(".prod-chip");
    if (!chip) return;
    selectProduct(chip.dataset.pid);
    handleCheck();
  });

  $("serviceTypeSelect").addEventListener("change", () => {
    updateServiceTypeHelp();
    const st = state.catalogs.service_types.find((x) => x.id === $("serviceTypeSelect").value);
    if (st && st.default_delivery_mode && ["parts", "onsite"].includes(st.default_delivery_mode)) {
      $("deliveryModeSelect").value = st.default_delivery_mode;
    }
    updateDefaultBadges();
    recomputeLocally();
  });

  $("deliveryModeSelect").addEventListener("change", () => {
    updateDefaultBadges();
    recomputeLocally();
  });

  $("resetDefaultsBtn").addEventListener("click", () => {
    if (state.currentSr) {
      applySrDefaults(state.currentSr);
      recomputeLocally();
    }
  });

  $("copySummaryBtn").addEventListener("click", () => copyToClipboard(buildCopyText(), $("copySummaryBtn")));

  $("stepsToggleBtn").addEventListener("click", () => setStepsExpanded($("stepsCollapseBody").hidden));
  $("matrixHeader").addEventListener("click", () => setMatrixExpanded($("matrixCollapseBody").hidden));
  $("evidenceHeader").addEventListener("click", () => setEvidenceExpanded($("evidenceCollapseBody").hidden));

  async function handleLoadSr() {
    const srNum = $("srInput").value.trim();
    if (!srNum) return;
    $("queryError").hidden = true;
    $("loadSrBtn").disabled = true;
    setLoading(true, `Loading ${srNum}...`);
    try {
      const data = await apiFetch(`/api/sr/${encodeURIComponent(srNum)}`);
      state.siteCoveredProducts = [];
      applySrDefaults(data.sr);
      $("queryStatusText").textContent = `Loaded ${data.sr.sr_number}. Click Check Contract.`;
    } catch (err) {
      if (err.status === 401) { showLoginView(); return; }
      $("queryError").textContent = err.message;
      $("queryError").hidden = false;
      $("queryStatusText").textContent = "";
    } finally {
      setLoading(false);
      $("loadSrBtn").disabled = false;
    }
  }

  async function handleLoadSite() {
    const fl = $("siteFlInput").value.trim();
    if (!fl) return;
    $("queryError").hidden = true;
    $("loadSiteBtn").disabled = true;
    setLoading(true, `Loading Site FL ${fl}...`);
    try {
      const data = await apiFetch(`/api/site/${encodeURIComponent(fl)}`);
      applySiteSummary(data);
      $("queryStatusText").textContent = `Loaded FL ${fl} (${state.siteCoveredProducts.length} covered product(s)).`;
    } catch (err) {
      if (err.status === 401) { showLoginView(); return; }
      $("queryError").textContent = err.message;
      $("queryError").hidden = false;
      $("queryStatusText").textContent = "";
    } finally {
      setLoading(false);
      $("loadSiteBtn").disabled = false;
    }
  }

  async function handleCheck(override = null) {
    $("queryError").hidden = true;
    $("instantRecalcBadge").hidden = true;

    if (state.lookupMode === "site") {
      const fl = $("siteFlInput").value.trim();
      if (!fl) {
        $("queryError").textContent = "Enter a Site FL number (6-12 digits, e.g. 0001234567).";
        $("queryError").hidden = false;
        return;
      }
      const chosenProductId = override?.productId || state.selectedProductId;
      if (!chosenProductId || chosenProductId === "sr_default") {
        $("queryError").textContent = "Select a target product or click a site covered product pill.";
        $("queryError").hidden = false;
        return;
      }
      $("checkBtn").disabled = true;
      $("loadSiteBtn").disabled = true;
      setLoading(true, `Checking Site FL ${fl}...`);
      try {
        const res = await apiFetch("/api/check-site", {
          method: "POST",
          body: JSON.stringify({
            site_fl: fl,
            product_id: chosenProductId,
            service_type_id: $("serviceTypeSelect").value || null,
            delivery_mode: override?.deliveryMode || $("deliveryModeSelect").value || null,
          }),
        });
        renderResult(res);
        $("queryStatusText").textContent = `Done: Site FL ${fl} (${VERDICT_BADGE_TEXT[res.verdict] || res.can_support})`;
      } catch (err) {
        if (err.status === 401) { showLoginView(); return; }
        $("queryError").textContent = err.message;
        $("queryError").hidden = false;
        $("queryStatusText").textContent = "";
      } finally {
        setLoading(false);
        $("checkBtn").disabled = false;
        $("loadSiteBtn").disabled = false;
      }
      return;
    }

    const srNum = $("srInput").value.trim();
    if (!srNum) {
      $("queryError").textContent = "Enter an SR number (e.g. 1-12345678901).";
      $("queryError").hidden = false;
      return;
    }
    $("checkBtn").disabled = true;
    $("loadSrBtn").disabled = true;
    setLoading(true, `Checking ${srNum}...`);

    const sameSr = state.currentSr && state.currentSr.sr_number.toUpperCase() === srNum.toUpperCase();
    const payload = {
      sr_number: srNum,
      product_id: override?.productId || (sameSr ? state.selectedProductId || null : null),
      service_type_id: sameSr ? $("serviceTypeSelect").value || null : null,
      delivery_mode: override?.deliveryMode || (sameSr ? $("deliveryModeSelect").value || null : null),
    };

    try {
      const res = await apiFetch("/api/check", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      renderResult(res);
      $("queryStatusText").textContent = `Done: ${res.sr_number} (${VERDICT_BADGE_TEXT[res.verdict] || res.can_support})`;
    } catch (err) {
      if (err.status === 401) { showLoginView(); return; }
      $("queryError").textContent = err.message;
      $("queryError").hidden = false;
      $("queryStatusText").textContent = "";
    } finally {
      setLoading(false);
      $("checkBtn").disabled = false;
      $("loadSrBtn").disabled = false;
    }
  }

  $("loadSrBtn").addEventListener("click", handleLoadSr);
  $("loadSiteBtn").addEventListener("click", handleLoadSite);
  $("checkBtn").addEventListener("click", () => handleCheck());
  $("srInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); handleCheck(); }
  });
  $("siteFlInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); handleLoadSite(); }
  });

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => setActiveDetailTab(tab.dataset.tab));
  });

  document.querySelectorAll(".filter-bar .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      state.agreementFilter = chip.dataset.filter;
      document.querySelectorAll(".filter-bar .chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      renderAgreementsTable();
    });
  });

  async function maybeRunUrlLookup() {
    const params = new URLSearchParams(window.location.search);
    const autoSr = (params.get("sr") || "").trim();
    const autoFl = (params.get("fl") || "").trim();
    if (!autoSr && !autoFl) return;

    const rawProd = (params.get("product") || "").trim();
    const rawMode = (params.get("mode") || "").trim();
    const autoCheck = params.get("autocheck") === "1";

    const validProd =
      rawProd &&
      (rawProd === "sr_default" || (state.catalogs?.products || []).some((p) => p.id === rawProd))
        ? rawProd
        : "";
    const validMode =
      rawMode && (state.catalogs?.delivery_modes || []).some((m) => m.id === rawMode)
        ? rawMode
        : "";

    window.history.replaceState({}, "", "/");

    if (autoSr) {
      setLookupMode("sr");
      $("srInput").value = autoSr;
      if (validProd) selectProduct(validProd);
      if (validMode) $("deliveryModeSelect").value = validMode;
      if (autoCheck) {
        await handleCheck({
          productId: validProd && validProd !== "sr_default" ? validProd : null,
          deliveryMode: validMode || null,
        });
      } else {
        await handleLoadSr();
      }
      return;
    }

    if (autoFl) {
      setLookupMode("site");
      $("siteFlInput").value = autoFl;
      if (validProd && validProd !== "sr_default") selectProduct(validProd);
      if (validMode) $("deliveryModeSelect").value = validMode;
      if (autoCheck && validProd && validProd !== "sr_default") {
        await handleCheck({ productId: validProd, deliveryMode: validMode || null });
      } else {
        await handleLoadSite();
      }
    }
  }

  (async function init() {
    try {
      const me = await apiFetch("/api/me");
      if (me.authenticated) {
        await loadCatalogsAndShow(me);
        await maybeRunUrlLookup();
      } else {
        showLoginView();
      }
    } catch {
      showLoginView();
    }
  })();
})();

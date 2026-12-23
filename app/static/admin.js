(() => {
  const PAGE_SIZE = 200;
  const state = {
    days: 30,
    handle: "",
    billable: "",
    search: "",
    excludeAdmins: false,
    adminHandle: "",
    offset: 0,
    totalLogs: 0,
  };

  const $ = (id) => document.getElementById(id);

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatLocalTime(isoUtc) {
    if (!isoUtc) return "—";
    const dt = new Date(isoUtc);
    if (Number.isNaN(dt.getTime())) return isoUtc;
    const y = dt.getFullYear();
    const m = String(dt.getMonth() + 1).padStart(2, "0");
    const d = String(dt.getDate()).padStart(2, "0");
    const hh = String(dt.getHours()).padStart(2, "0");
    const mm = String(dt.getMinutes()).padStart(2, "0");
    const ss = String(dt.getSeconds()).padStart(2, "0");
    return `${y}-${m}-${d} ${hh}:${mm}:${ss}`;
  }

  function verdictTag(v) {
    const map = {
      covered: ["COVERED", "tag-active"],
      grace_period: ["GRACE", "tag-grace"],
      conditional: ["VERIFY", "tag-pending"],
      not_covered: ["NOT COVERED", "tag-expired"],
    };
    const [txt, cls] = map[v] || [v || "—", "tag-none"];
    return `<span class="tag ${cls}">${esc(txt)}</span>`;
  }

  function billableTag(flag, lookupType) {
    const f = (flag || "").trim().toUpperCase();
    if (f === "Y") {
      return `<span class="tag tag-billable-y" title="SR Billable Flag = Y">&#9888; Y</span>`;
    }
    if (f === "N") {
      return `<span class="tag tag-billable-n" title="SR Billable Flag = N">&#10003; N</span>`;
    }
    if (lookupType === "site") {
      return `<span class="muted" title="Site FL lookup (no SR)">—</span>`;
    }
    return `<span class="muted">—</span>`;
  }

  function buildQueryParams(includePaging = true) {
    const qs = new URLSearchParams();
    qs.set("days", String(state.days));
    if (state.handle) qs.set("handle", state.handle);
    if (state.billable) qs.set("billable", state.billable);
    if (state.search) qs.set("search", state.search);
    if (state.excludeAdmins) qs.set("exclude_admins", "true");
    if (includePaging) {
      qs.set("limit", String(PAGE_SIZE));
      qs.set("offset", String(state.offset));
    }
    return qs.toString();
  }

  function updateExcludeAdminBtn() {
    const btn = $("excludeAdminsBtn");
    if (!btn) return;
    const tag = state.adminHandle ? ` (${state.adminHandle})` : "";
    btn.classList.toggle("active", state.excludeAdmins);
    btn.setAttribute("aria-pressed", state.excludeAdmins ? "true" : "false");
    btn.textContent = state.excludeAdmins ? `✓ Admin Excluded${tag}` : `Exclude Admin${tag}`;
  }

  function updateExportLink() {
    $("exportCsvLink").href = `/api/admin/usage/export.csv?${buildQueryParams(false)}`;
  }

  async function apiFetch(url) {
    const resp = await fetch(url, { credentials: "same-origin" });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.detail || `Request failed (HTTP ${resp.status})`);
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  function renderDashboard(data) {
    const s = data.summary || {};
    const vb = s.verdict_breakdown || {};

    $("kpiTotalChecks").textContent = String(s.total_checks ?? 0);
    $("kpiChecksSplit").textContent = `SR Checks: ${s.sr_checks ?? 0} · Site FL Checks: ${s.site_checks ?? 0}`;

    $("kpiUniqueUsers").textContent = String(s.unique_users ?? 0);
    $("kpiActiveSessions").textContent = `Active Sessions Now: ${s.active_sessions ?? 0}`;

    $("kpiUniqueSrs").textContent = String(s.unique_srs ?? 0);
    $("kpiBillableSplit").innerHTML =
      `<span class="tag tag-billable-y">&#9888; Y: ${s.billable_y ?? 0}</span> ` +
      `<span class="tag tag-billable-n">&#10003; N: ${s.billable_n ?? 0}</span>`;

    $("kpiVerdictTop").textContent = `${vb.covered ?? 0} Covered`;
    $("kpiVerdictSub").textContent =
      `Grace: ${vb.grace_period ?? 0} · Verify: ${vb.conditional ?? 0} · Not Covered: ${vb.not_covered ?? 0}`;

    // Populate user dropdown preserving selection
    const userSel = $("userFilterSelect");
    const avail = data.available_users || [];
    const curHandle = state.handle;
    userSel.innerHTML =
      `<option value="">All Users (${avail.length})</option>` +
      avail
        .map((u) => {
          const lbl = u.display_name ? `${u.display_name} (${u.handle})` : u.handle;
          return `<option value="${esc(u.handle)}">${esc(lbl)}</option>`;
        })
        .join("");
    userSel.value = curHandle;

    // Daily trend bars
    const trend = data.daily_trend || [];
    if (trend.length) {
      $("dailyTrendCard").hidden = false;
      const maxChecks = Math.max(1, ...trend.map((d) => d.checks || 0));
      $("dailyTrendMeta").textContent = `${trend.length} active day(s)`;
      $("dailyTrendBars").innerHTML = trend
        .slice(-30)
        .map((d) => {
          const pct = Math.max(6, Math.round(((d.checks || 0) / maxChecks) * 100));
          const shortDay = (d.day_utc || "").slice(5);
          return `
            <div class="trend-col" title="${esc(d.day_utc)}: ${d.checks} check(s), ${d.unique_users} user(s)">
              <div class="trend-val">${d.checks}</div>
              <div class="trend-bar-wrap"><div class="trend-bar" style="height:${pct}%"></div></div>
              <div class="trend-day">${esc(shortDay)}</div>
            </div>`;
        })
        .join("");
    } else {
      $("dailyTrendCard").hidden = true;
    }

    // By User table
    const users = data.by_user || [];
    $("userCountBadge").textContent = String(users.length);
    const byUserTbody = $("byUserTbody");
    if (!users.length) {
      byUserTbody.innerHTML = `<tr><td colspan="8" class="muted" style="text-align:center;padding:18px;">No usage records in this period yet.</td></tr>`;
    } else {
      byUserTbody.innerHTML = users
        .map((u) => {
          const isSelected = state.handle && state.handle === u.handle;
          return `
            <tr class="clickable-row${isSelected ? " selected-row" : ""}" data-handle="${esc(u.handle)}">
              <td><strong>${esc(u.display_name || u.handle)}</strong></td>
              <td><code>${esc(u.handle)}</code></td>
              <td><strong>${u.check_count ?? 0}</strong></td>
              <td>${u.sr_checks ?? 0}</td>
              <td>${u.site_checks ?? 0}</td>
              <td>${u.unique_srs ?? 0}</td>
              <td>${u.login_count ?? 0}</td>
              <td style="white-space:nowrap;" title="${esc(u.last_seen_utc)}">${esc(formatLocalTime(u.last_seen_utc))}</td>
            </tr>`;
        })
        .join("");

      byUserTbody.querySelectorAll("tr.clickable-row").forEach((tr) => {
        tr.addEventListener("click", () => {
          const h = tr.dataset.handle || "";
          state.handle = state.handle === h ? "" : h;
          state.offset = 0;
          loadUsage();
        });
      });
    }

    // Detailed logs table
    const logs = data.recent_checks || [];
    state.totalLogs = Number(data.total_matching_logs || 0);
    $("logCountBadge").textContent = String(state.totalLogs);
    const startIdx = state.totalLogs ? state.offset + 1 : 0;
    const endIdx = Math.min(state.totalLogs, state.offset + logs.length);
    $("logWindowNote").textContent = state.totalLogs
      ? `Showing ${startIdx}–${endIdx} of ${state.totalLogs}`
      : "No check logs match current filters.";

    const pageNum = Math.floor(state.offset / PAGE_SIZE) + 1;
    const totalPages = Math.max(1, Math.ceil(state.totalLogs / PAGE_SIZE));
    $("pageStatusText").textContent = `Page ${pageNum} / ${totalPages}`;
    $("prevPageBtn").disabled = state.offset <= 0;
    $("nextPageBtn").disabled = state.offset + PAGE_SIZE >= state.totalLogs;

    const logsTbody = $("logsTbody");
    if (!logs.length) {
      logsTbody.innerHTML = `<tr><td colspan="10" class="muted" style="text-align:center;padding:18px;">No checks recorded for these filters.</td></tr>`;
    } else {
      logsTbody.innerHTML = logs
        .map((r) => {
          const isSr = r.lookup_type === "sr" && r.sr_number;
          let targetHtml = "—";
          if (isSr) {
            const checkQs = new URLSearchParams({ sr: r.sr_number, autocheck: "1" });
            if (r.product_id) checkQs.set("product", r.product_id);
            if (r.delivery_mode) checkQs.set("mode", r.delivery_mode);
            const reportSrUrl = `https://report.avaya.com/siebelreports/casedetails.aspx?case_id=${encodeURIComponent(r.sr_number)}`;
            const flPart = r.site_fl ? `FL ${esc(r.site_fl)} · ` : "";
            targetHtml =
              `<a class="admin-case-link" href="/?${esc(checkQs.toString())}" target="_blank" rel="noopener" title="Open in new tab and run Check Contract">${esc(r.sr_number)}</a>` +
              `<div class="muted">${flPart}<a href="${esc(reportSrUrl)}" target="_blank" rel="noopener" title="Open raw SR on report.avaya.com">&#8599; Report</a></div>`;
          } else if (r.site_fl) {
            const siteQs = new URLSearchParams({ fl: r.site_fl, autocheck: "1" });
            if (r.product_id) siteQs.set("product", r.product_id);
            if (r.delivery_mode) siteQs.set("mode", r.delivery_mode);
            const reportFlUrl = `https://report.avaya.com/siebelreports/fldrill.aspx?site_id=${encodeURIComponent(r.site_fl)}`;
            targetHtml =
              `<a class="admin-case-link" href="/?${esc(siteQs.toString())}" target="_blank" rel="noopener" title="Open Site FL in new tab and run Check Contract">FL ${esc(r.site_fl)}</a>` +
              `<div class="muted"><a href="${esc(reportFlUrl)}" target="_blank" rel="noopener" title="Open raw Site on report.avaya.com">&#8599; Report</a></div>`;
          }
          const typeLabel = r.action === "check_site" ? "Site FL" : "SR";
          const durSec = r.duration_ms ? `${(r.duration_ms / 1000).toFixed(1)}s` : "—";
          const userHtml = r.display_name
            ? `<strong>${esc(r.display_name)}</strong><div class="muted">${esc(r.handle)}</div>`
            : `<strong>${esc(r.handle)}</strong>`;
          return `
            <tr>
              <td style="white-space:nowrap;" title="${esc(r.timestamp_utc)}">${esc(formatLocalTime(r.timestamp_utc))}</td>
              <td>${userHtml}</td>
              <td><span class="tag tag-none">${esc(typeLabel)}</span></td>
              <td style="white-space:nowrap;">${targetHtml}</td>
              <td style="white-space:nowrap;">${billableTag(r.billable_flag, r.lookup_type)}</td>
              <td>${esc(r.account_name || "—")}</td>
              <td>${esc(r.product_label || "—")}</td>
              <td>${esc(r.service_type || "—")}<div class="muted">${esc(r.delivery_mode || "")}</div></td>
              <td style="white-space:nowrap;">${verdictTag(r.verdict)}</td>
              <td style="white-space:nowrap;" class="muted">${esc(durSec)}</td>
            </tr>`;
        })
        .join("");
    }
    updateExportLink();
  }

  async function loadUsage() {
    $("adminError").hidden = true;
    try {
      const data = await apiFetch(`/api/admin/usage?${buildQueryParams(true)}`);
      renderDashboard(data);
    } catch (err) {
      if (err.status === 401) {
        window.location.href = "/";
        return;
      }
      $("adminError").textContent = err.message;
      $("adminError").hidden = false;
    }
  }

  document.querySelectorAll(".admin-filter-card .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".admin-filter-card .seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.days = Number(btn.dataset.days || 0);
      state.offset = 0;
      loadUsage();
    });
  });

  $("excludeAdminsBtn").addEventListener("click", () => {
    state.excludeAdmins = !state.excludeAdmins;
    if (state.excludeAdmins && state.handle && state.adminHandle && state.handle.toUpperCase() === state.adminHandle.toUpperCase()) {
      state.handle = "";
    }
    state.offset = 0;
    updateExcludeAdminBtn();
    loadUsage();
  });

  $("userFilterSelect").addEventListener("change", () => {
    state.handle = $("userFilterSelect").value;
    state.offset = 0;
    loadUsage();
  });

  $("billableFilterSelect").addEventListener("change", () => {
    state.billable = $("billableFilterSelect").value;
    state.offset = 0;
    loadUsage();
  });

  $("applyFilterBtn").addEventListener("click", () => {
    state.search = $("searchInput").value.trim();
    state.offset = 0;
    loadUsage();
  });

  $("searchInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      state.search = $("searchInput").value.trim();
      state.offset = 0;
      loadUsage();
    }
  });

  $("refreshBtn").addEventListener("click", () => loadUsage());
  $("prevPageBtn").addEventListener("click", () => {
    state.offset = Math.max(0, state.offset - PAGE_SIZE);
    loadUsage();
  });
  $("nextPageBtn").addEventListener("click", () => {
    if (state.offset + PAGE_SIZE < state.totalLogs) {
      state.offset += PAGE_SIZE;
      loadUsage();
    }
  });

  (async function init() {
    try {
      const me = await apiFetch("/api/me");
      if (!me.authenticated) {
        window.location.href = "/";
        return;
      }
      if (!me.is_admin) {
        $("adminError").textContent = "Admin access required.";
        $("adminError").hidden = false;
        return;
      }
      const handle = (me.handle || "").trim();
      const fullName = (me.display_name || "").trim();
      state.adminHandle = handle.toUpperCase();
      updateExcludeAdminBtn();
      $("adminUserBadge").textContent =
        fullName && fullName.toUpperCase() !== handle.toUpperCase()
          ? `${fullName} (${handle})`
          : handle;
      await loadUsage();
    } catch (err) {
      $("adminError").textContent = err.message;
      $("adminError").hidden = false;
    }
  })();
})();

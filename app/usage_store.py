"""Thread-safe SQLite usage analytics & audit log store (stdlib only)."""
from __future__ import annotations

from contextlib import closing
import csv
import io
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _csv_safe(value: Any) -> str:
    """Prevent spreadsheet formula injection on exported text cells."""
    text = str(value if value is not None else "")
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


class UsageStore:
    """Persistent, thread-safe usage tracker backed by SQLite (WAL mode)."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            with closing(self._connect()) as conn:
                with conn:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute("PRAGMA synchronous=NORMAL")
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS usage_events (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            timestamp_utc TEXT NOT NULL,
                            handle TEXT NOT NULL,
                            display_name TEXT NOT NULL DEFAULT '',
                            action TEXT NOT NULL,
                            lookup_type TEXT NOT NULL DEFAULT '',
                            sr_number TEXT NOT NULL DEFAULT '',
                            site_fl TEXT NOT NULL DEFAULT '',
                            account_name TEXT NOT NULL DEFAULT '',
                            product_id TEXT NOT NULL DEFAULT '',
                            product_label TEXT NOT NULL DEFAULT '',
                            service_type TEXT NOT NULL DEFAULT '',
                            delivery_mode TEXT NOT NULL DEFAULT '',
                            verdict TEXT NOT NULL DEFAULT '',
                            billable_flag TEXT NOT NULL DEFAULT '',
                            duration_ms INTEGER NOT NULL DEFAULT 0,
                            client_ip TEXT NOT NULL DEFAULT ''
                        )
                        """
                    )
                    cols = {r["name"] for r in conn.execute("PRAGMA table_info(usage_events)").fetchall()}
                    if "billable_flag" not in cols:
                        conn.execute("ALTER TABLE usage_events ADD COLUMN billable_flag TEXT NOT NULL DEFAULT ''")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage_events(timestamp_utc DESC)")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_handle ON usage_events(handle)")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_action ON usage_events(action)")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_sr ON usage_events(sr_number)")

    def record_event(
        self,
        *,
        handle: str,
        display_name: str = "",
        action: str,
        lookup_type: str = "",
        sr_number: str = "",
        site_fl: str = "",
        account_name: str = "",
        product_id: str = "",
        product_label: str = "",
        service_type: str = "",
        delivery_mode: str = "",
        verdict: str = "",
        billable_flag: str = "",
        duration_ms: int = 0,
        client_ip: str = "",
        timestamp_utc: str | None = None,
    ) -> None:
        """Record a usage event (never stores credentials)."""
        ts = timestamp_utc or _utc_now_iso()
        norm_handle = (handle or "").strip().upper()
        if not norm_handle:
            return
        norm_billable = (billable_flag or "").strip().upper()
        if norm_billable not in ("Y", "N"):
            norm_billable = ""
        with self._lock:
            with closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO usage_events (
                            timestamp_utc, handle, display_name, action, lookup_type,
                            sr_number, site_fl, account_name, product_id, product_label,
                            service_type, delivery_mode, verdict, billable_flag, duration_ms, client_ip
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ts,
                            norm_handle,
                            (display_name or "").strip(),
                            (action or "").strip(),
                            (lookup_type or "").strip(),
                            (sr_number or "").strip(),
                            (site_fl or "").strip(),
                            (account_name or "").strip()[:160],
                            (product_id or "").strip(),
                            (product_label or "").strip()[:120],
                            (service_type or "").strip()[:80],
                            (delivery_mode or "").strip()[:40],
                            (verdict or "").strip()[:32],
                            norm_billable,
                            max(0, int(duration_ms or 0)),
                            (client_ip or "").strip()[:64],
                        ),
                    )

    def _build_where(
        self,
        *,
        days: int = 30,
        handle: str = "",
        search: str = "",
        billable: str = "",
        exclude_handles: set[str] | None = None,
        checks_only: bool = False,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if checks_only:
            clauses.append("action IN ('check_sr', 'check_site')")
        if days and days > 0:
            if days == 1:
                cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
            else:
                cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            clauses.append("timestamp_utc >= ?")
            params.append(cutoff)
        if handle and handle.strip():
            clauses.append("handle = ?")
            params.append(handle.strip().upper())
        excl = sorted({h.strip().upper() for h in (exclude_handles or set()) if h and h.strip()})
        if excl:
            placeholders = ", ".join("?" for _ in excl)
            clauses.append(f"handle NOT IN ({placeholders})")
            params.extend(excl)
        bill_u = (billable or "").strip().upper()
        if bill_u in ("Y", "N"):
            clauses.append("billable_flag = ?")
            params.append(bill_u)
        if search and search.strip():
            like = f"%{search.strip()}%"
            clauses.append(
                "(sr_number LIKE ? OR site_fl LIKE ? OR account_name LIKE ? OR product_label LIKE ? OR handle LIKE ? OR display_name LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return where_sql, params

    def get_dashboard(
        self,
        *,
        days: int = 30,
        handle: str = "",
        search: str = "",
        billable: str = "",
        exclude_handles: set[str] | None = None,
        limit: int = 200,
        offset: int = 0,
        active_sessions: int = 0,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit or 200), 1000))
        offset = max(0, int(offset or 0))

        all_where, all_params = self._build_where(
            days=days, handle=handle, search=search, billable=billable,
            exclude_handles=exclude_handles, checks_only=False,
        )
        chk_where, chk_params = self._build_where(
            days=days, handle=handle, search=search, billable=billable,
            exclude_handles=exclude_handles, checks_only=True,
        )
        win_where, win_params = self._build_where(
            days=days, exclude_handles=exclude_handles, checks_only=False,
        )

        with closing(self._connect()) as conn:
            summary_row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total_checks,
                    SUM(CASE WHEN action = 'check_sr' THEN 1 ELSE 0 END) AS sr_checks,
                    SUM(CASE WHEN action = 'check_site' THEN 1 ELSE 0 END) AS site_checks,
                    COUNT(DISTINCT handle) AS checking_users,
                    COUNT(DISTINCT CASE WHEN sr_number != '' AND lookup_type = 'sr' THEN sr_number END) AS unique_srs,
                    SUM(CASE WHEN verdict = 'covered' THEN 1 ELSE 0 END) AS v_covered,
                    SUM(CASE WHEN verdict = 'grace_period' THEN 1 ELSE 0 END) AS v_grace,
                    SUM(CASE WHEN verdict = 'conditional' THEN 1 ELSE 0 END) AS v_verify,
                    SUM(CASE WHEN verdict = 'not_covered' THEN 1 ELSE 0 END) AS v_not_covered,
                    SUM(CASE WHEN billable_flag = 'Y' THEN 1 ELSE 0 END) AS billable_y,
                    SUM(CASE WHEN billable_flag = 'N' THEN 1 ELSE 0 END) AS billable_n
                FROM usage_events
                {chk_where}
                """,
                chk_params,
            ).fetchone()

            total_users_row = conn.execute(
                f"SELECT COUNT(DISTINCT handle) AS total_users FROM usage_events {all_where}",
                all_params,
            ).fetchone()

            by_user_rows = conn.execute(
                f"""
                SELECT
                    handle,
                    MAX(CASE WHEN display_name != '' THEN display_name ELSE '' END) AS display_name,
                    SUM(CASE WHEN action IN ('check_sr', 'check_site') THEN 1 ELSE 0 END) AS check_count,
                    SUM(CASE WHEN action = 'check_sr' THEN 1 ELSE 0 END) AS sr_checks,
                    SUM(CASE WHEN action = 'check_site' THEN 1 ELSE 0 END) AS site_checks,
                    COUNT(DISTINCT CASE WHEN action = 'check_sr' AND sr_number != '' THEN sr_number END) AS unique_srs,
                    SUM(CASE WHEN action = 'login' THEN 1 ELSE 0 END) AS login_count,
                    MIN(timestamp_utc) AS first_seen_utc,
                    MAX(timestamp_utc) AS last_seen_utc
                FROM usage_events
                {all_where}
                GROUP BY handle
                ORDER BY check_count DESC, last_seen_utc DESC
                """,
                all_params,
            ).fetchall()

            all_known_users = conn.execute(
                f"""
                SELECT
                    handle,
                    MAX(CASE WHEN display_name != '' THEN display_name ELSE '' END) AS display_name
                FROM usage_events
                {win_where}
                GROUP BY handle
                ORDER BY handle ASC
                """,
                win_params,
            ).fetchall()

            daily_rows = conn.execute(
                f"""
                SELECT
                    substr(timestamp_utc, 1, 10) AS day_utc,
                    COUNT(*) AS checks,
                    COUNT(DISTINCT handle) AS unique_users
                FROM usage_events
                {chk_where}
                GROUP BY day_utc
                ORDER BY day_utc ASC
                """,
                chk_params,
            ).fetchall()

            log_rows = conn.execute(
                f"""
                SELECT
                    id, timestamp_utc, handle, display_name, action, lookup_type,
                    sr_number, site_fl, account_name, product_id, product_label,
                    service_type, delivery_mode, verdict, billable_flag, duration_ms, client_ip
                FROM usage_events
                {chk_where}
                ORDER BY timestamp_utc DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                [*chk_params, limit, offset],
            ).fetchall()

        total_checks = int(summary_row["total_checks"] or 0)
        return {
            "filters": {
                "days": days,
                "handle": (handle or "").strip().upper(),
                "search": (search or "").strip(),
                "billable": (billable or "").strip().upper(),
                "limit": limit,
                "offset": offset,
            },
            "summary": {
                "total_checks": total_checks,
                "sr_checks": int(summary_row["sr_checks"] or 0),
                "site_checks": int(summary_row["site_checks"] or 0),
                "unique_users": int(total_users_row["total_users"] or 0),
                "checking_users": int(summary_row["checking_users"] or 0),
                "unique_srs": int(summary_row["unique_srs"] or 0),
                "active_sessions": int(active_sessions),
                "billable_y": int(summary_row["billable_y"] or 0),
                "billable_n": int(summary_row["billable_n"] or 0),
                "verdict_breakdown": {
                    "covered": int(summary_row["v_covered"] or 0),
                    "grace_period": int(summary_row["v_grace"] or 0),
                    "conditional": int(summary_row["v_verify"] or 0),
                    "not_covered": int(summary_row["v_not_covered"] or 0),
                },
            },
            "by_user": [dict(r) for r in by_user_rows],
            "available_users": [dict(r) for r in all_known_users],
            "daily_trend": [dict(r) for r in daily_rows],
            "recent_checks": [dict(r) for r in log_rows],
            "total_matching_logs": total_checks,
        }

    def export_csv(
        self,
        *,
        days: int = 30,
        handle: str = "",
        search: str = "",
        billable: str = "",
        exclude_handles: set[str] | None = None,
    ) -> str:
        chk_where, chk_params = self._build_where(
            days=days, handle=handle, search=search, billable=billable,
            exclude_handles=exclude_handles, checks_only=True,
        )
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"""
                SELECT
                    timestamp_utc, handle, display_name, action, lookup_type,
                    sr_number, site_fl, account_name, product_label,
                    service_type, delivery_mode, verdict, billable_flag, duration_ms, client_ip
                FROM usage_events
                {chk_where}
                ORDER BY timestamp_utc DESC, id DESC
                LIMIT 10000
                """,
                chk_params,
            ).fetchall()

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "Timestamp (UTC)", "Handle", "Display Name", "Action", "Lookup Type",
            "SR Number", "Site FL", "Account Name", "Target Product",
            "Service Type", "Delivery Mode", "Billable Flag", "Verdict", "Duration (ms)", "Client IP",
        ])
        for r in rows:
            writer.writerow([
                _csv_safe(r["timestamp_utc"]),
                _csv_safe(r["handle"]),
                _csv_safe(r["display_name"]),
                _csv_safe(r["action"]),
                _csv_safe(r["lookup_type"]),
                _csv_safe(r["sr_number"]),
                _csv_safe(r["site_fl"]),
                _csv_safe(r["account_name"]),
                _csv_safe(r["product_label"]),
                _csv_safe(r["service_type"]),
                _csv_safe(r["delivery_mode"]),
                _csv_safe(r["billable_flag"]),
                _csv_safe(r["verdict"]),
                r["duration_ms"],
                _csv_safe(r["client_ip"]),
            ])
        return buf.getvalue()

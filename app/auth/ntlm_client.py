"""Strict read-only NTLM HTTP client for report.avaya.com.

Security properties:
- Credentials are passed to curl via stdin (`--config -`), never via CLI argv
  and never written to persistent files.
- Requests are hard-locked to HTTPS GET on report.avaya.com allowlisted paths.
- Bounded concurrency prevents overwhelming report.avaya.com IIS/Siebel queries.
"""
from __future__ import annotations

import re
import subprocess
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlparse

ALLOWED_HOST = "report.avaya.com"
ALLOWED_PATH_PREFIXES: tuple[str, ...] = (
    "/siebelreports/",
    "/details/",
)
SESSION_LOCK_MARKER = "currently have a session of this report running"


class ReportAuthError(RuntimeError):
    """Raised when report.avaya.com rejects credentials (HTTP 401/403)."""


class ReportFetchError(RuntimeError):
    """Raised when report.avaya.com cannot be reached or times out."""


@dataclass(frozen=True)
class FetchResponse:
    url: str
    final_url: str
    status_code: int
    body: str


def validate_report_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != ALLOWED_HOST:
        raise ValueError(f"Refused URL outside https://{ALLOWED_HOST}: {url}")
    path = parsed.path or "/"
    if path != "/" and not any(path.lower().startswith(p) for p in ALLOWED_PATH_PREFIXES):
        raise ValueError(f"Refused path outside allowlist: {path}")
    return url


def _curl_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "")


class ReportClient:
    """Per-session read-only client backed by curl NTLM over stdin config."""

    def __init__(
        self,
        username: str,
        password: str,
        *,
        timeout_seconds: int = 35,
        max_concurrency: int = 3,
        retries: int = 1,
    ) -> None:
        self._username = username.strip()
        self._password = password
        self._timeout = timeout_seconds
        self._retries = max(0, retries)
        self._sem = threading.Semaphore(max(1, max_concurrency))
        self._path_locks_guard = threading.Lock()
        self._path_locks: dict[str, threading.Lock] = {}

    def _lock_for_url(self, url: str) -> threading.Lock:
        """Serialize same-endpoint requests per user so ASP.NET never hits its per-report session lock."""
        path_key = (urlparse(url).path or "/").lower()
        with self._path_locks_guard:
            lock = self._path_locks.get(path_key)
            if lock is None:
                lock = threading.Lock()
                self._path_locks[path_key] = lock
            return lock

    @property
    def username(self) -> str:
        return self._username

    def clear_secrets(self) -> None:
        self._password = ""

    def get(self, url: str, *, timeout_seconds: int | None = None) -> FetchResponse:
        validate_report_url(url)
        if not self._username or not self._password:
            raise ReportAuthError("Session credentials are not available; please sign in again.")

        timeout = timeout_seconds or self._timeout
        cfg = (
            "silent\n"
            "show-error\n"
            "location\n"
            "ntlm\n"
            f'user = "{_curl_escape(self._username)}:{_curl_escape(self._password)}"\n'
            'user-agent = "Mozilla/5.0"\n'
            f"max-time = {int(timeout)}\n"
            f'url = "{_curl_escape(url)}"\n'
            'write-out = "\\n__FINAL_URL__:%{url_effective}\\n__HTTP_CODE__:%{http_code}"\n'
        )

        last_err: Exception | None = None
        path_lock = self._lock_for_url(url)
        max_attempts = max(self._retries + 1, 3)

        for attempt in range(max_attempts):
            with path_lock, self._sem:
                try:
                    proc = subprocess.run(
                        ["curl", "--config", "-"],
                        input=cfg,
                        capture_output=True,
                        text=True,
                        timeout=timeout + 10,
                        errors="replace",
                    )
                except subprocess.TimeoutExpired as exc:
                    last_err = ReportFetchError(f"Request timed out fetching {url}")
                    if attempt < self._retries:
                        continue
                    raise last_err from exc

            if proc.returncode != 0:
                last_err = ReportFetchError(
                    f"Transport error (curl exit {proc.returncode}) fetching report page"
                )
                if proc.returncode == 28 and attempt < self._retries:
                    continue
                raise last_err

            out = proc.stdout
            m = re.search(r"\n__FINAL_URL__:(.*)\n__HTTP_CODE__:(\d+)\s*$", out)
            if not m:
                raise ReportFetchError("Unexpected response format from report.avaya.com")
            final_url = m.group(1).strip()
            status_code = int(m.group(2))
            body = out[: m.start()]

            if status_code in (401, 403):
                raise ReportAuthError(
                    "report.avaya.com rejected the login (HTTP 401/403). "
                    "Please check your Global Handle and password."
                )

            # report.avaya.com returns HTTP 200 with 0 data rows when the same user already has
            # an in-flight execution of that .aspx report page. Retry with short backoff.
            if status_code == 200 and SESSION_LOCK_MARKER in body.lower():
                last_err = ReportFetchError(
                    "report.avaya.com session lock: another instance of this report is still running for your handle."
                )
                if attempt + 1 < max_attempts:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                raise last_err

            return FetchResponse(
                url=url,
                final_url=final_url,
                status_code=status_code,
                body=body,
            )

        raise last_err or ReportFetchError("Failed to fetch page from report.avaya.com")

    def verify_login(self) -> dict[str, str]:
        """Verify credentials via a lightweight read-only employee page fetch."""
        handle = self._username.split("\\")[-1].split("@")[0].upper()
        url = f"https://{ALLOWED_HOST}/siebelreports/employeedrill.aspx?UserHandle={handle}"
        resp = self.get(url, timeout_seconds=25)
        if resp.status_code != 200:
            raise ReportAuthError(
                f"Login verification failed (HTTP {resp.status_code})."
            )
        # Extract full display name from employeedrill.aspx (e.g., <a id="hlName">JANE DOE</a>)
        display_name = handle
        m_name = re.search(
            r'id=["\'](?:hlName|lName|lblUserName|lUser)["\'][^>]*>(.*?)</(?:a|span)>',
            resp.body,
            re.I | re.S,
        )
        if not m_name:
            m_name = re.search(
                r"<td[^>]*>\s*Name:\s*</td>\s*<td[^>]*>(.*?)</td>",
                resp.body,
                re.I | re.S,
            )
        if m_name:
            cleaned = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m_name.group(1))).strip()
            if cleaned:
                display_name = cleaned
        return {"handle": handle, "display_name": display_name}


def build_report_url(path: str) -> str:
    cleaned = (path or "").strip()
    if cleaned.lower().startswith("http://report.avaya.com/"):
        cleaned = "https://" + cleaned[len("http://"):]
    if cleaned.startswith("https://"):
        return validate_report_url(cleaned)
    if cleaned.startswith("//report.avaya.com/"):
        return validate_report_url("https:" + cleaned)
    if cleaned.startswith("/"):
        return validate_report_url(f"https://{ALLOWED_HOST}{cleaned}")
    return validate_report_url(f"https://{ALLOWED_HOST}/siebelreports/{cleaned.lstrip('/')}")

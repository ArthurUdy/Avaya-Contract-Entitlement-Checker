"""In-memory per-user session store.

Sessions hold ReportClient instances strictly in RAM with idle expiration.
Nothing is persisted to disk; logout immediately clears credentials from memory.
"""
from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field

from app.auth.ntlm_client import ReportClient


@dataclass
class UserSession:
    token: str
    handle: str
    display_name: str
    client: ReportClient
    created_at: float = field(default_factory=time.monotonic)
    last_seen_at: float = field(default_factory=time.monotonic)


class SessionStore:
    def __init__(self, *, idle_ttl_seconds: int = 1800, max_sessions: int = 200) -> None:
        self._ttl = max(60, idle_ttl_seconds)
        self._max_sessions = max(10, max_sessions)
        self._lock = threading.Lock()
        self._sessions: dict[str, UserSession] = {}

    def _evict_expired_locked(self, now: float) -> None:
        expired = [
            tok for tok, sess in self._sessions.items()
            if (now - sess.last_seen_at) > self._ttl
        ]
        for tok in expired:
            sess = self._sessions.pop(tok, None)
            if sess is not None:
                sess.client.clear_secrets()

    def create(self, handle: str, display_name: str, client: ReportClient) -> UserSession:
        now = time.monotonic()
        token = secrets.token_urlsafe(32)
        sess = UserSession(
            token=token,
            handle=handle,
            display_name=display_name,
            client=client,
            created_at=now,
            last_seen_at=now,
        )
        with self._lock:
            self._evict_expired_locked(now)
            if len(self._sessions) >= self._max_sessions:
                oldest_tok = min(self._sessions, key=lambda t: self._sessions[t].last_seen_at)
                old = self._sessions.pop(oldest_tok, None)
                if old is not None:
                    old.client.clear_secrets()
            self._sessions[token] = sess
        return sess

    def get(self, token: str | None) -> UserSession | None:
        if not token:
            return None
        now = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now)
            sess = self._sessions.get(token)
            if sess is not None:
                sess.last_seen_at = now
            return sess

    def delete(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            sess = self._sessions.pop(token, None)
            if sess is not None:
                sess.client.clear_secrets()

    def active_count(self) -> int:
        now = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now)
            return len(self._sessions)

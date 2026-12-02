"""Storage adapters for SQLite (local), Google Sheets (Apps Script), and Supabase."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from config import DEFAULT_WALLETS, SQLITE_PATH, ensure_data_dir

APP_TZ = timezone(timedelta(hours=int(os.environ.get("FINAI_TZ_OFFSET", "7"))))

# Lightweight in-memory TTL cache for remote cloud backends (Google Sheets / Supabase)
_CLOUD_CACHE_LOCK = threading.Lock()
_CLOUD_CACHE: dict[str, tuple[float, Any]] = {}
_CLOUD_CACHE_TTL = 60.0  # seconds


def clear_storage_cache() -> None:
    with _CLOUD_CACHE_LOCK:
        _CLOUD_CACHE.clear()


def _cache_get(key: str) -> Any:
    with _CLOUD_CACHE_LOCK:
        item = _CLOUD_CACHE.get(key)
        if not item:
            return None
        expires, value = item
        if time.time() > expires:
            _CLOUD_CACHE.pop(key, None)
            return None
        return value


def _cache_set(key: str, value: Any) -> None:
    with _CLOUD_CACHE_LOCK:
        _CLOUD_CACHE[key] = (time.time() + _CLOUD_CACHE_TTL, value)


def _now_local() -> datetime:
    return datetime.now(APP_TZ)


def _now_iso() -> str:
    return _now_local().replace(tzinfo=None).isoformat(timespec="seconds")


def _parse_date_or_month(raw_val: Any, want_month: bool = False) -> str:
    """Safely parse YYYY-MM-DD / YYYY-MM, including ISO UTC timestamps from Google Sheets."""
    s = str(raw_val or "").strip().lstrip("'")
    if not s:
        return _now_local().strftime("%Y-%m" if want_month else "%Y-%m-%d")

    # Handle ISO UTC timestamp like "2026-11-30T17:00:00.000Z" (Google Sheets GMT+7 shift!)
    if "T" in s and (s.endswith("Z") or "+" in s[10:] or "-" in s[10:]):
        try:
            iso = s[:-1] + "+00:00" if s.endswith("Z") else s
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is not None:
                dt = dt.astimezone(APP_TZ)
            return dt.strftime("%Y-%m" if want_month else "%Y-%m-%d")
        except ValueError:
            pass

    if want_month:
        m = re.match(r"^(\d{4})-(\d{1,2})", s)
        if m:
            return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}"
        return _now_local().strftime("%Y-%m")

    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return _now_local().strftime("%Y-%m-%d")


class StorageError(Exception):
    """Raised when a storage backend operation fails."""


def normalize_transaction(raw: dict[str, Any]) -> dict[str, Any]:
    tx_id = str(raw.get("id") or uuid.uuid4())
    tx_type = str(raw.get("type") or "expense").lower()
    if tx_type not in ("expense", "income"):
        tx_type = "expense"

    try:
        amount = round(float(raw.get("amount", 0)), 2)
    except (TypeError, ValueError):
        amount = 0.0
    if amount < 0:
        amount = abs(amount)

    date_str = _parse_date_or_month(raw.get("date"), want_month=False)
    category = str(raw.get("category") or ("Thu nhập khác" if tx_type == "income" else "Chi tiêu khác")).strip()
    description = str(raw.get("description") or "").strip()
    merchant = str(raw.get("merchant") or "").strip()
    source = str(raw.get("source") or "manual").strip().lower()
    if source not in ("manual", "text", "voice", "image"):
        source = "manual"
    ai_provider = str(raw.get("ai_provider") or "").strip()
    note = str(raw.get("note") or "").strip()
    wallet = str(raw.get("wallet") or "Ví cá nhân").strip() or "Ví cá nhân"
    created_at = str(raw.get("created_at") or _now_iso())

    return {
        "id": tx_id,
        "date": date_str,
        "type": tx_type,
        "amount": amount,
        "category": category,
        "description": description,
        "merchant": merchant,
        "source": source,
        "ai_provider": ai_provider,
        "note": note,
        "wallet": wallet,
        "created_at": created_at,
    }


def normalize_budget(raw: dict[str, Any]) -> dict[str, Any]:
    month = _parse_date_or_month(raw.get("month"), want_month=True)
    category = str(raw.get("category") or "__TOTAL__").strip()
    wallet = str(raw.get("wallet") or "").strip()  # "" = all wallets
    try:
        amount = round(float(raw.get("amount", 0)), 2)
    except (TypeError, ValueError):
        amount = 0.0
    if amount < 0:
        amount = 0.0
    budget_id = str(raw.get("id") or (f"{month}::{wallet}::{category}" if wallet else f"{month}::{category}"))
    return {
        "id": budget_id,
        "month": month,
        "wallet": wallet,
        "category": category,
        "amount": amount,
        "updated_at": str(raw.get("updated_at") or _now_iso()),
    }


def normalize_wallet(raw: dict[str, Any]) -> dict[str, Any]:
    name = str(raw.get("name") or "").strip()
    if not name:
        raise StorageError("Tên ví không được để trống.")
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    wallet_id = str(raw.get("id") or slug or uuid.uuid4().hex[:10])
    icon = str(raw.get("icon") or "👛").strip() or "👛"
    color = str(raw.get("color") or "#4f46e5").strip() or "#4f46e5"
    try:
        initial_balance = round(float(raw.get("initial_balance", 0) or 0), 2)
    except (TypeError, ValueError):
        initial_balance = 0.0
    note = str(raw.get("note") or "").strip()
    created_at = str(raw.get("created_at") or _now_iso())
    return {
        "id": wallet_id,
        "name": name,
        "icon": icon,
        "color": color,
        "initial_balance": initial_balance,
        "note": note,
        "created_at": created_at,
    }


class BaseStorage:
    provider_name = "base"

    def list_transactions(self, month: str | None = None) -> list[dict[str, Any]]:
        raise NotImplementedError

    def add_transactions(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        raise NotImplementedError

    def update_transaction(self, tx_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def delete_transaction(self, tx_id: str) -> bool:
        raise NotImplementedError

    def list_budgets(self, month: str | None = None) -> list[dict[str, Any]]:
        raise NotImplementedError

    def upsert_budget(self, budget: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def delete_budget(self, month: str, category: str, wallet: str = "") -> bool:
        raise NotImplementedError

    def list_wallets(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def upsert_wallet(self, wallet: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def delete_wallet(self, wallet_id: str) -> bool:
        raise NotImplementedError

    def test_connection(self) -> dict[str, Any]:
        raise NotImplementedError


class SQLiteStorage(BaseStorage):
    provider_name = "sqlite"

    def __init__(self, db_path: Path | None = None) -> None:
        ensure_data_dir()
        self.db_path = db_path or SQLITE_PATH
        self._init_db()

    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id TEXT PRIMARY KEY,
                    date TEXT NOT NULL,
                    type TEXT NOT NULL,
                    amount REAL NOT NULL,
                    category TEXT NOT NULL,
                    description TEXT NOT NULL,
                    merchant TEXT DEFAULT '',
                    source TEXT DEFAULT 'manual',
                    ai_provider TEXT DEFAULT '',
                    note TEXT DEFAULT '',
                    wallet TEXT DEFAULT 'Ví cá nhân',
                    created_at TEXT NOT NULL
                )
                """
            )
            # Safe schema migration for existing SQLite databases
            tx_cols = {row["name"] for row in conn.execute("PRAGMA table_info(transactions)").fetchall()}
            if "wallet" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN wallet TEXT DEFAULT 'Ví cá nhân'")
                conn.execute("UPDATE transactions SET wallet = 'Ví cá nhân' WHERE wallet IS NULL OR wallet = ''")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS budgets (
                    id TEXT PRIMARY KEY,
                    month TEXT NOT NULL,
                    wallet TEXT DEFAULT '',
                    category TEXT NOT NULL,
                    amount REAL NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(month, wallet, category)
                )
                """
            )
            b_cols = {row["name"] for row in conn.execute("PRAGMA table_info(budgets)").fetchall()}
            if "wallet" not in b_cols:
                # Migrate legacy budgets table (which had UNIQUE(month, category)) to support per-wallet budgets
                conn.execute("ALTER TABLE budgets RENAME TO budgets_legacy")
                conn.execute(
                    """
                    CREATE TABLE budgets (
                        id TEXT PRIMARY KEY,
                        month TEXT NOT NULL,
                        wallet TEXT DEFAULT '',
                        category TEXT NOT NULL,
                        amount REAL NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE(month, wallet, category)
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO budgets (id, month, wallet, category, amount, updated_at)
                    SELECT id, month, '', category, amount, updated_at FROM budgets_legacy
                    """
                )
                conn.execute("DROP TABLE budgets_legacy")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS wallets (
                    id TEXT PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    icon TEXT DEFAULT '👛',
                    color TEXT DEFAULT '#4f46e5',
                    initial_balance REAL DEFAULT 0,
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            w_count = conn.execute("SELECT COUNT(*) FROM wallets").fetchone()[0]
            if w_count == 0:
                now = _now_iso()
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO wallets (id, name, icon, color, initial_balance, note, created_at)
                    VALUES (:id, :name, :icon, :color, :initial_balance, :note, :created_at)
                    """,
                    [{**w, "created_at": now} for w in DEFAULT_WALLETS],
                )

            conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_budget_month ON budgets(month)")

    def list_transactions(self, month: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if month:
                rows = conn.execute(
                    "SELECT * FROM transactions WHERE date LIKE ? ORDER BY date DESC, created_at DESC",
                    (f"{month}%",),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM transactions ORDER BY date DESC, created_at DESC"
                ).fetchall()
        return [normalize_transaction(dict(r)) for r in rows]

    def add_transactions(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        saved = [normalize_transaction(item) for item in items]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO transactions
                (id, date, type, amount, category, description, merchant, source, ai_provider, note, wallet, created_at)
                VALUES (:id, :date, :type, :amount, :category, :description, :merchant, :source, :ai_provider, :note, :wallet, :created_at)
                """,
                saved,
            )
        return saved

    def update_transaction(self, tx_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            if not row:
                raise StorageError("Không tìm thấy giao dịch cần cập nhật.")
            merged = dict(row)
            merged.update(updates)
            merged["id"] = tx_id
            normalized = normalize_transaction(merged)
            conn.execute(
                """
                UPDATE transactions
                SET date=:date, type=:type, amount=:amount, category=:category,
                    description=:description, merchant=:merchant, source=:source,
                    ai_provider=:ai_provider, note=:note, wallet=:wallet
                WHERE id=:id
                """,
                normalized,
            )
        return normalized

    def delete_transaction(self, tx_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
        return cur.rowcount > 0

    def list_budgets(self, month: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if month:
                rows = conn.execute(
                    "SELECT * FROM budgets WHERE month = ? ORDER BY category ASC",
                    (month,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM budgets ORDER BY month DESC, category ASC").fetchall()
        return [normalize_budget(dict(r)) for r in rows]

    def upsert_budget(self, budget: dict[str, Any]) -> dict[str, Any]:
        norm = normalize_budget(budget)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO budgets (id, month, wallet, category, amount, updated_at)
                VALUES (:id, :month, :wallet, :category, :amount, :updated_at)
                ON CONFLICT(month, wallet, category) DO UPDATE SET
                    amount = excluded.amount,
                    updated_at = excluded.updated_at
                """,
                norm,
            )
        return norm

    def delete_budget(self, month: str, category: str, wallet: str = "") -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM budgets WHERE month = ? AND wallet = ? AND category = ?",
                (month, wallet or "", category),
            )
        return cur.rowcount > 0

    def list_wallets(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM wallets ORDER BY created_at ASC, name ASC").fetchall()
        return [normalize_wallet(dict(r)) for r in rows]

    def upsert_wallet(self, wallet: dict[str, Any]) -> dict[str, Any]:
        norm = normalize_wallet(wallet)
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM wallets WHERE id = ?", (norm["id"],)).fetchone()
            old_name = existing["name"] if existing else None
            # Check duplicate name on a different wallet id
            dup = conn.execute(
                "SELECT id FROM wallets WHERE lower(name) = lower(?) AND id != ?",
                (norm["name"], norm["id"]),
            ).fetchone()
            if dup:
                raise StorageError(f"Ví '{norm['name']}' đã tồn tại.")

            conn.execute(
                """
                INSERT INTO wallets (id, name, icon, color, initial_balance, note, created_at)
                VALUES (:id, :name, :icon, :color, :initial_balance, :note, :created_at)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    icon = excluded.icon,
                    color = excluded.color,
                    initial_balance = excluded.initial_balance,
                    note = excluded.note
                """,
                norm,
            )
            # If wallet was renamed, keep transactions & budgets linked cleanly
            if old_name and old_name != norm["name"]:
                conn.execute("UPDATE transactions SET wallet = ? WHERE wallet = ?", (norm["name"], old_name))
                conn.execute("UPDATE budgets SET wallet = ? WHERE wallet = ?", (norm["name"], old_name))
        return norm

    def delete_wallet(self, wallet_id: str) -> bool:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM wallets").fetchall()
            if len(rows) <= 1:
                raise StorageError("Cần giữ lại ít nhất 1 ví.")
            target = next((r for r in rows if r["id"] == wallet_id), None)
            if not target:
                return False
            fallback = next((r for r in rows if r["id"] != wallet_id), None)
            fallback_name = fallback["name"] if fallback else "Ví cá nhân"
            conn.execute("UPDATE transactions SET wallet = ? WHERE wallet = ?", (fallback_name, target["name"]))
            conn.execute("DELETE FROM budgets WHERE wallet = ?", (target["name"],))
            cur = conn.execute("DELETE FROM wallets WHERE id = ?", (wallet_id,))
        return cur.rowcount > 0

    def test_connection(self) -> dict[str, Any]:
        with self._connect() as conn:
            tx_count = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            b_count = conn.execute("SELECT COUNT(*) FROM budgets").fetchone()[0]
        return {
            "ok": True,
            "provider": "sqlite",
            "message": f"SQLite cục bộ sẵn sàng ({tx_count} giao dịch, {b_count} hạn mức).",
        }


class GoogleSheetsStorage(BaseStorage):
    """Syncs with a user's Google Sheet via a deployed Google Apps Script Web App."""

    provider_name = "google_sheets"

    def __init__(self, webapp_url: str, token: str = "") -> None:
        if not webapp_url:
            raise StorageError("Chưa cấu hình Google Apps Script Web App URL.")
        self.webapp_url = webapp_url.strip()
        self.token = token.strip()

    def _call(self, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = {
            "action": action,
            "token": self.token,
            "payload": payload or {},
        }
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.webapp_url,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")[:300]
            raise StorageError(f"Google Sheets HTTP {e.code}: {err_body}") from e
        except urllib.error.URLError as e:
            raise StorageError(f"Không kết nối được Google Sheets Web App: {e.reason}") from e

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as e:
            raise StorageError(
                "Google Apps Script không trả về JSON hợp lệ. Hãy kiểm tra quyền truy cập 'Anyone' khi Deploy."
            ) from e

        if not parsed.get("ok"):
            raise StorageError(parsed.get("error") or "Google Sheets trả về lỗi không xác định.")
        return parsed

    def list_transactions(self, month: str | None = None) -> list[dict[str, Any]]:
        cache_key = f"gs:{self.webapp_url}:tx:all"
        cached = _cache_get(cache_key)
        if cached is None:
            res = self._call("list_transactions", {"month": ""})
            cached = [normalize_transaction(x) for x in res.get("transactions", [])]
            cached.sort(key=lambda x: (x["date"], x["created_at"]), reverse=True)
            _cache_set(cache_key, cached)
        if month:
            return [t for t in cached if str(t.get("date", "")).startswith(month)]
        return list(cached)

    def add_transactions(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        saved = [normalize_transaction(item) for item in items]
        self._call("add_transactions", {"transactions": saved})
        clear_storage_cache()
        return saved

    def update_transaction(self, tx_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        existing = [t for t in self.list_transactions() if t["id"] == tx_id]
        if not existing:
            raise StorageError("Không tìm thấy giao dịch trong Google Sheets.")
        merged = dict(existing[0])
        merged.update(updates)
        merged["id"] = tx_id
        norm = normalize_transaction(merged)
        self._call("update_transaction", {"transaction": norm})
        clear_storage_cache()
        return norm

    def delete_transaction(self, tx_id: str) -> bool:
        res = self._call("delete_transaction", {"id": tx_id})
        clear_storage_cache()
        return bool(res.get("deleted", True))

    def list_budgets(self, month: str | None = None) -> list[dict[str, Any]]:
        cache_key = f"gs:{self.webapp_url}:budgets:all"
        cached = _cache_get(cache_key)
        if cached is None:
            # Fetch ALL budgets and filter locally so old Apps Scripts with Date-shifted month still match!
            res = self._call("list_budgets", {"month": ""})
            cached = [normalize_budget(x) for x in res.get("budgets", [])]
            _cache_set(cache_key, cached)
        if month:
            return [b for b in cached if b.get("month") == month]
        return list(cached)

    def upsert_budget(self, budget: dict[str, Any]) -> dict[str, Any]:
        norm = normalize_budget(budget)
        self._call("upsert_budget", {"budget": norm})
        clear_storage_cache()
        return norm

    def delete_budget(self, month: str, category: str, wallet: str = "") -> bool:
        res = self._call("delete_budget", {"month": month, "category": category, "wallet": wallet or ""})
        clear_storage_cache()
        return bool(res.get("deleted", True))

    def list_wallets(self) -> list[dict[str, Any]]:
        cache_key = f"gs:{self.webapp_url}:wallets:all"
        cached = _cache_get(cache_key)
        if cached is not None:
            return list(cached)
        try:
            res = self._call("list_wallets", {})
            rows = [normalize_wallet(w) for w in res.get("wallets", [])]
            if not rows:
                rows = [normalize_wallet(w) for w in DEFAULT_WALLETS]
            _cache_set(cache_key, rows)
            return list(rows)
        except StorageError:
            # Backward compatibility if user hasn't updated Google Apps Script yet
            return [normalize_wallet(w) for w in DEFAULT_WALLETS]

    def upsert_wallet(self, wallet: dict[str, Any]) -> dict[str, Any]:
        norm = normalize_wallet(wallet)
        self._call("upsert_wallet", {"wallet": norm})
        clear_storage_cache()
        return norm

    def delete_wallet(self, wallet_id: str) -> bool:
        res = self._call("delete_wallet", {"id": wallet_id})
        clear_storage_cache()
        return bool(res.get("deleted", True))

    def test_connection(self) -> dict[str, Any]:
        res = self._call("ping")
        return {
            "ok": True,
            "provider": "google_sheets",
            "message": res.get("message") or "Kết nối Google Sheets thành công!",
        }


class SupabaseStorage(BaseStorage):
    """Syncs with Supabase Postgres via PostgREST API."""

    provider_name = "supabase"

    def __init__(self, project_url: str, anon_key: str) -> None:
        if not project_url or not anon_key:
            raise StorageError("Chưa cấu hình Supabase Project URL hoặc Anon Key.")
        self.base_url = project_url.rstrip("/")
        self.anon_key = anon_key.strip()

    def _request(
        self,
        method: str,
        path: str,
        payload: Any = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        url = f"{self.base_url}/rest/v1/{path}"
        headers = {
            "apikey": self.anon_key,
            "Authorization": f"Bearer {self.anon_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else None
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", errors="replace")[:350]
            raise StorageError(f"Supabase HTTP {e.code}: {err}") from e
        except urllib.error.URLError as e:
            raise StorageError(f"Không kết nối được Supabase: {e.reason}") from e

    def list_transactions(self, month: str | None = None) -> list[dict[str, Any]]:
        cache_key = f"sb:{self.base_url}:tx:all"
        cached = _cache_get(cache_key)
        if cached is None:
            rows = self._request("GET", "transactions?select=*&order=date.desc,created_at.desc") or []
            cached = [normalize_transaction(r) for r in rows]
            _cache_set(cache_key, cached)
        if month:
            return [t for t in cached if str(t.get("date", "")).startswith(month)]
        return list(cached)

    def add_transactions(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        saved = [normalize_transaction(item) for item in items]
        self._request(
            "POST",
            "transactions",
            payload=saved,
            extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
        )
        clear_storage_cache()
        return saved

    def update_transaction(self, tx_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        encoded_id = urllib.parse.quote(tx_id, safe="")
        rows = self._request("GET", f"transactions?id=eq.{encoded_id}&select=*") or []
        if not rows:
            raise StorageError("Không tìm thấy giao dịch trên Supabase.")
        merged = dict(rows[0])
        merged.update(updates)
        merged["id"] = tx_id
        norm = normalize_transaction(merged)
        self._request(
            "PATCH",
            f"transactions?id=eq.{encoded_id}",
            payload=norm,
            extra_headers={"Prefer": "return=representation"},
        )
        clear_storage_cache()
        return norm

    def delete_transaction(self, tx_id: str) -> bool:
        encoded_id = urllib.parse.quote(tx_id, safe="")
        self._request("DELETE", f"transactions?id=eq.{encoded_id}")
        clear_storage_cache()
        return True

    def list_budgets(self, month: str | None = None) -> list[dict[str, Any]]:
        cache_key = f"sb:{self.base_url}:budgets:all"
        cached = _cache_get(cache_key)
        if cached is None:
            rows = self._request("GET", "budgets?select=*&order=month.desc,category.asc") or []
            cached = [normalize_budget(r) for r in rows]
            _cache_set(cache_key, cached)
        if month:
            return [b for b in cached if b.get("month") == month]
        return list(cached)

    def upsert_budget(self, budget: dict[str, Any]) -> dict[str, Any]:
        norm = normalize_budget(budget)
        self._request(
            "POST",
            "budgets?on_conflict=month,category",
            payload=[norm],
            extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
        )
        clear_storage_cache()
        return norm

    def delete_budget(self, month: str, category: str, wallet: str = "") -> bool:
        enc_m = urllib.parse.quote(month, safe="")
        enc_c = urllib.parse.quote(category, safe="")
        q = f"budgets?month=eq.{enc_m}&category=eq.{enc_c}"
        if wallet:
            enc_w = urllib.parse.quote(wallet, safe="")
            q += f"&wallet=eq.{enc_w}"
        self._request("DELETE", q)
        clear_storage_cache()
        return True

    def list_wallets(self) -> list[dict[str, Any]]:
        cache_key = f"sb:{self.base_url}:wallets:all"
        cached = _cache_get(cache_key)
        if cached is not None:
            return list(cached)
        try:
            rows = self._request("GET", "wallets?select=*&order=created_at.asc,name.asc") or []
            parsed = [normalize_wallet(r) for r in rows]
            if not parsed:
                parsed = [normalize_wallet(w) for w in DEFAULT_WALLETS]
            _cache_set(cache_key, parsed)
            return list(parsed)
        except StorageError:
            return [normalize_wallet(w) for w in DEFAULT_WALLETS]

    def upsert_wallet(self, wallet: dict[str, Any]) -> dict[str, Any]:
        norm = normalize_wallet(wallet)
        self._request(
            "POST",
            "wallets?on_conflict=id",
            payload=[norm],
            extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
        )
        clear_storage_cache()
        return norm

    def delete_wallet(self, wallet_id: str) -> bool:
        enc_id = urllib.parse.quote(wallet_id, safe="")
        self._request("DELETE", f"wallets?id=eq.{enc_id}")
        clear_storage_cache()
        return True

    def test_connection(self) -> dict[str, Any]:
        rows = self._request("GET", "transactions?select=id&limit=1")
        _ = self._request("GET", "budgets?select=id&limit=1")
        return {
            "ok": True,
            "provider": "supabase",
            "message": f"Kết nối Supabase thành công! (Bảng transactions & budgets hoạt động, mẫu: {len(rows or [])} dòng).",
        }


def get_storage(config: dict[str, Any], sqlite_path: Path | None = None, strict: bool = False) -> BaseStorage:
    provider = config.get("storage_provider", "sqlite")
    if provider == "google_sheets":
        url = str(config.get("google_sheets_url") or "").strip()
        if url or strict:
            return GoogleSheetsStorage(
                webapp_url=url,
                token=str(config.get("google_sheets_token") or ""),
            )
        return SQLiteStorage(db_path=sqlite_path)
    if provider == "supabase":
        url = str(config.get("supabase_url") or "").strip()
        key = str(config.get("supabase_anon_key") or "").strip()
        if (url and key) or strict:
            return SupabaseStorage(project_url=url, anon_key=key)
        return SQLiteStorage(db_path=sqlite_path)
    return SQLiteStorage(db_path=sqlite_path)

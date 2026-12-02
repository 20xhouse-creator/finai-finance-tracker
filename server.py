"""FinAI Personal Finance Web Server (Python stdlib, zero external dependencies)."""

from __future__ import annotations

import csv
import io
import json
import mimetypes
import os
import sys
import urllib.parse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ai_service import AIError, parse_expense_with_ai, test_ai_connection
from auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    b64url_encode,
    check_rate_limit,
    clear_failed_attempts,
    create_session_token,
    extract_cookie,
    hash_pin,
    is_pin_enabled,
    is_pin_env_managed,
    issue_webauthn_challenge,
    record_failed_attempt,
    validate_pin_format,
    verify_biometric_cert,
    verify_pin_against_config,
    verify_session_token,
    verify_webauthn_assertion,
    verify_webauthn_registration,
)
from config import (
    BASE_DIR,
    DEFAULT_CATEGORIES,
    INTERNAL_PIN_FIELDS,
    get_public_config,
    load_config,
    save_config,
)
from storage import APP_TZ, SQLiteStorage, StorageError, clear_storage_cache, get_storage

STATIC_DIR = BASE_DIR / "static"
INTEGRATIONS_DIR = BASE_DIR / "integrations"
MAX_BODY_BYTES = 25 * 1024 * 1024  # 25 MB (enough for voice recordings & receipt images)


def _prev_month(month: str) -> str:
    y, m = map(int, month.split("-"))
    if m == 1:
        return f"{y - 1:04d}-12"
    return f"{y:04d}-{m - 1:02d}"


def _last_n_months(month: str, n: int = 6) -> list[str]:
    y, m = map(int, month.split("-"))
    res: list[str] = []
    for _ in range(n):
        res.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    res.reverse()
    return res


def compute_dashboard(
    all_transactions: list[dict[str, Any]],
    month_budgets: list[dict[str, Any]],
    month: str,
    warn_percent: int = 80,
    wallets: list[dict[str, Any]] | None = None,
    wallet_filter: str = "",
) -> dict[str, Any]:
    # 1. Compute live balances for every wallet across ALL time + current month
    wallet_list = wallets or [
        {"id": "vi-ca-nhan", "name": "Ví cá nhân", "icon": "👤", "color": "#4f46e5", "initial_balance": 0.0, "note": ""},
        {"id": "vi-gia-dinh", "name": "Ví gia đình", "icon": "🏠", "color": "#10b981", "initial_balance": 0.0, "note": ""},
    ]
    w_stats: dict[str, dict[str, Any]] = {}
    for w in wallet_list:
        w_stats[w["name"]] = {
            **w,
            "all_income": 0.0,
            "all_expense": 0.0,
            "month_income": 0.0,
            "month_expense": 0.0,
            "month_tx_count": 0,
        }

    for t in all_transactions:
        wname = str(t.get("wallet") or "Ví cá nhân").strip() or "Ví cá nhân"
        if wname not in w_stats:
            w_stats[wname] = {
                "id": wname.lower().replace(" ", "-"),
                "name": wname,
                "icon": "👛",
                "color": "#64748b",
                "initial_balance": 0.0,
                "note": "",
                "all_income": 0.0,
                "all_expense": 0.0,
                "month_income": 0.0,
                "month_expense": 0.0,
                "month_tx_count": 0,
            }
        amt = float(t.get("amount", 0))
        is_inc = t.get("type") == "income"
        if is_inc:
            w_stats[wname]["all_income"] += amt
        else:
            w_stats[wname]["all_expense"] += amt
        if str(t.get("date", "")).startswith(month):
            w_stats[wname]["month_tx_count"] += 1
            if is_inc:
                w_stats[wname]["month_income"] += amt
            else:
                w_stats[wname]["month_expense"] += amt

    wallet_summaries = []
    total_wallet_balance = 0.0
    for wname, st in w_stats.items():
        bal = round(float(st.get("initial_balance", 0)) + st["all_income"] - st["all_expense"], 2)
        total_wallet_balance += bal
        wallet_summaries.append(
            {
                "id": st["id"],
                "name": st["name"],
                "icon": st["icon"],
                "color": st["color"],
                "initial_balance": round(float(st.get("initial_balance", 0)), 2),
                "note": st.get("note", ""),
                "balance": bal,
                "month_income": round(st["month_income"], 2),
                "month_expense": round(st["month_expense"], 2),
                "month_tx_count": st["month_tx_count"],
            }
        )

    # 2. Apply active wallet filter to dashboard metrics & charts
    wf = (wallet_filter or "").strip()
    scoped_all_txs = (
        [t for t in all_transactions if (t.get("wallet") or "Ví cá nhân") == wf]
        if wf
        else all_transactions
    )
    scoped_budgets = [b for b in month_budgets if (b.get("wallet") or "") == wf]

    month_txs = [t for t in scoped_all_txs if str(t.get("date", "")).startswith(month)]

    total_income = sum(float(t.get("amount", 0)) for t in month_txs if t.get("type") == "income")
    total_expense = sum(float(t.get("amount", 0)) for t in month_txs if t.get("type") == "expense")
    net_balance = total_income - total_expense
    savings_rate = round((net_balance / total_income) * 100, 1) if total_income > 0 else 0.0

    # Category breakdown (expenses)
    cat_meta = {c["name"]: c for c in DEFAULT_CATEGORIES}
    expense_by_cat: dict[str, float] = defaultdict(float)
    income_by_cat: dict[str, float] = defaultdict(float)
    daily_map: dict[str, dict[str, float]] = defaultdict(lambda: {"income": 0.0, "expense": 0.0})

    for t in month_txs:
        amt = float(t.get("amount", 0))
        day = str(t.get("date", ""))[:10]
        if t.get("type") == "income":
            income_by_cat[t.get("category", "Thu nhập khác")] += amt
            daily_map[day]["income"] += amt
        else:
            expense_by_cat[t.get("category", "Chi tiêu khác")] += amt
            daily_map[day]["expense"] += amt

    category_breakdown = []
    for cat_name, amt in sorted(expense_by_cat.items(), key=lambda kv: kv[1], reverse=True):
        meta = cat_meta.get(cat_name, {"icon": "📦", "color": "#64748b"})
        pct = round((amt / total_expense) * 100, 1) if total_expense > 0 else 0.0
        category_breakdown.append(
            {
                "category": cat_name,
                "amount": round(amt, 2),
                "percent": pct,
                "icon": meta["icon"],
                "color": meta["color"],
            }
        )

    # Daily trend inside the month
    daily_series = [
        {
            "date": day,
            "day": day[-2:],
            "income": round(vals["income"], 2),
            "expense": round(vals["expense"], 2),
        }
        for day, vals in sorted(daily_map.items())
    ]

    # Last 6 months trend
    months_6 = _last_n_months(month, 6)
    monthly_acc: dict[str, dict[str, float]] = {m: {"income": 0.0, "expense": 0.0} for m in months_6}
    for t in scoped_all_txs:
        tx_m = str(t.get("date", ""))[:7]
        if tx_m in monthly_acc:
            amt = float(t.get("amount", 0))
            if t.get("type") == "income":
                monthly_acc[tx_m]["income"] += amt
            else:
                monthly_acc[tx_m]["expense"] += amt

    monthly_series = [
        {
            "month": m,
            "income": round(monthly_acc[m]["income"], 2),
            "expense": round(monthly_acc[m]["expense"], 2),
        }
        for m in months_6
    ]

    # Budget evaluation & warnings
    budget_items = []
    alerts = []
    overall_budget = 0.0

    for b in scoped_budgets:
        cat = b["category"]
        limit_amt = float(b["amount"])
        if limit_amt <= 0:
            continue
        spent = total_expense if cat == "__TOTAL__" else expense_by_cat.get(cat, 0.0)
        if cat == "__TOTAL__":
            overall_budget = limit_amt
        ratio = round((spent / limit_amt) * 100, 1) if limit_amt > 0 else 0.0
        status = "ok"
        if ratio >= 100:
            status = "exceeded"
        elif ratio >= warn_percent:
            status = "warning"

        label = "Tổng ngân sách tháng" if cat == "__TOTAL__" else cat
        meta = cat_meta.get(cat, {"icon": "🎯", "color": "#6366f1"})
        item = {
            "category": cat,
            "label": label,
            "icon": "🎯" if cat == "__TOTAL__" else meta["icon"],
            "color": "#6366f1" if cat == "__TOTAL__" else meta["color"],
            "limit": round(limit_amt, 2),
            "spent": round(spent, 2),
            "remaining": round(limit_amt - spent, 2),
            "percent": ratio,
            "status": status,
        }
        budget_items.append(item)

        if status == "exceeded":
            alerts.append(
                {
                    "level": "danger",
                    "category": cat,
                    "label": label,
                    "percent": ratio,
                    "message": f"{label} đã vượt hạn mức {ratio}% (vượt {round(spent - limit_amt):,} đ).".replace(
                        ",", "."
                    ),
                }
            )
        elif status == "warning":
            alerts.append(
                {
                    "level": "warning",
                    "category": cat,
                    "label": label,
                    "percent": ratio,
                    "message": f"{label} đã dùng {ratio}% hạn mức tháng (còn lại {round(limit_amt - spent):,} đ).".replace(
                        ",", "."
                    ),
                }
            )

    # Sort overall budget first, then highest usage percent
    budget_items.sort(key=lambda x: (0 if x["category"] == "__TOTAL__" else 1, -x["percent"]))
    alerts.sort(key=lambda x: (0 if x["level"] == "danger" else 1, -x["percent"]))

    return {
        "month": month,
        "wallet": wf,
        "summary": {
            "total_income": round(total_income, 2),
            "total_expense": round(total_expense, 2),
            "net_balance": round(net_balance, 2),
            "savings_rate": savings_rate,
            "transaction_count": len(month_txs),
            "overall_budget": round(overall_budget, 2),
            "overall_budget_percent": round((total_expense / overall_budget) * 100, 1)
            if overall_budget > 0
            else 0.0,
            "total_wallet_balance": round(total_wallet_balance, 2),
        },
        "wallets": wallet_summaries,
        "category_breakdown": category_breakdown,
        "daily_series": daily_series,
        "monthly_series": monthly_series,
        "budgets": budget_items,
        "alerts": alerts,
        "recent_transactions": month_txs[:8],
    }


def build_demo_data(month: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    prev1 = _prev_month(month)
    prev2 = _prev_month(prev1)
    y, m = month.split("-")

    txs = [
        {"date": f"{y}-{m}-01", "type": "income", "amount": 22000000, "category": "Lương", "description": "Lương tháng", "merchant": "Công ty", "source": "text", "ai_provider": "demo", "note": "Chuyển khoản định kỳ"},
        {"date": f"{y}-{m}-02", "type": "expense", "amount": 5500000, "category": "Nhà cửa", "description": "Tiền thuê nhà + dịch vụ", "merchant": "Chủ nhà", "source": "image", "ai_provider": "demo", "note": "Ảnh biên lai chuyển khoản"},
        {"date": f"{y}-{m}-03", "type": "expense", "amount": 920000, "category": "Hóa đơn & Tiện ích", "description": "Tiền điện & Internet tháng", "merchant": "EVN / FPT", "source": "image", "ai_provider": "demo", "note": ""},
        {"date": f"{y}-{m}-04", "type": "expense", "amount": 65000, "category": "Ăn uống", "description": "Phở bò tái chín + trà đá", "merchant": "Phở Lý Quốc Sư", "source": "voice", "ai_provider": "demo", "note": "Ghi âm nhanh buổi sáng"},
        {"date": f"{y}-{m}-05", "type": "expense", "amount": 120000, "category": "Di chuyển", "description": "Đổ xăng đầy bình", "merchant": "Petrolimex", "source": "voice", "ai_provider": "demo", "note": ""},
        {"date": f"{y}-{m}-07", "type": "expense", "amount": 1450000, "category": "Mua sắm", "description": "Đi siêu thị đồ ăn tuần + gia dụng", "merchant": "WinMart", "source": "image", "ai_provider": "demo", "note": "Hóa đơn siêu thị 12 món"},
        {"date": f"{y}-{m}-09", "type": "expense", "amount": 480000, "category": "Ăn uống", "description": "Ăn lẩu tối cuối tuần với bạn", "merchant": "Kichi-Kichi", "source": "image", "ai_provider": "demo", "note": "Đã chia hóa đơn"},
        {"date": f"{y}-{m}-11", "type": "expense", "amount": 350000, "category": "Giải trí", "description": "Vé xem phim IMAX + bắp nước", "merchant": "CGV", "source": "text", "ai_provider": "demo", "note": ""},
        {"date": f"{y}-{m}-13", "type": "income", "amount": 3500000, "category": "Thưởng & Hoa hồng", "description": "Thưởng hoàn thành dự án", "merchant": "Dự án freelance", "source": "text", "ai_provider": "demo", "note": ""},
        {"date": f"{y}-{m}-15", "type": "expense", "amount": 290000, "category": "Sức khỏe", "description": "Mua vitamin & thuốc cảm", "merchant": "Nhà thuốc Long Châu", "source": "image", "ai_provider": "demo", "note": ""},
        {"date": f"{y}-{m}-17", "type": "expense", "amount": 1850000, "category": "Ăn uống", "description": "Tiền ăn trưa & cà phê nửa tháng", "merchant": "Nhiều quán", "source": "voice", "ai_provider": "demo", "note": ""},
        {"date": f"{y}-{m}-19", "type": "expense", "amount": 680000, "category": "Giáo dục", "description": "Mua sách kỹ thuật & khóa học online", "merchant": "Fahasa", "source": "text", "ai_provider": "demo", "note": ""},
        {"date": f"{y}-{m}-21", "type": "expense", "amount": 850000, "category": "Mua sắm", "description": "Mua giày chạy bộ sale", "merchant": "Shopee", "source": "text", "ai_provider": "demo", "note": ""},
        {"date": f"{y}-{m}-24", "type": "expense", "amount": 950000, "category": "Ăn uống", "description": "Tiệc sinh nhật gia đình", "merchant": "Nhà hàng Gogi", "source": "voice", "ai_provider": "demo", "note": ""},
        # Previous months for 6-month chart trend
        {"date": f"{prev1}-01", "type": "income", "amount": 22000000, "category": "Lương", "description": "Lương tháng trước", "merchant": "Công ty", "source": "manual", "ai_provider": "demo", "note": ""},
        {"date": f"{prev1}-05", "type": "expense", "amount": 5500000, "category": "Nhà cửa", "description": "Tiền nhà tháng trước", "merchant": "Chủ nhà", "source": "manual", "ai_provider": "demo", "note": ""},
        {"date": f"{prev1}-12", "type": "expense", "amount": 3200000, "category": "Ăn uống", "description": "Tổng ăn uống tháng trước", "merchant": "", "source": "manual", "ai_provider": "demo", "note": ""},
        {"date": f"{prev1}-20", "type": "expense", "amount": 2900000, "category": "Mua sắm", "description": "Mua sắm & tiện ích", "merchant": "", "source": "manual", "ai_provider": "demo", "note": ""},
        {"date": f"{prev2}-01", "type": "income", "amount": 21000000, "category": "Lương", "description": "Lương 2 tháng trước", "merchant": "Công ty", "source": "manual", "ai_provider": "demo", "note": ""},
        {"date": f"{prev2}-10", "type": "expense", "amount": 10800000, "category": "Nhà cửa", "description": "Tổng chi cố định & sinh hoạt", "merchant": "", "source": "manual", "ai_provider": "demo", "note": ""},
    ]

    budgets = [
        {"month": month, "category": "__TOTAL__", "amount": 15000000},
        {"month": month, "category": "Ăn uống", "amount": 3000000},       # > 100% -> triggers danger alert!
        {"month": month, "category": "Mua sắm", "amount": 2500000},       # ~92% -> triggers warning alert!
        {"month": month, "category": "Di chuyển", "amount": 1000000},
        {"month": month, "category": "Giải trí", "amount": 1000000},
        {"month": month, "category": "Hóa đơn & Tiện ích", "amount": 1200000},
    ]
    return txs, budgets


class FinanceRequestHandler(BaseHTTPRequestHandler):
    server_version = "FinAI/1.0"
    config_path: Path | None = None
    sqlite_path: Path | None = None

    def log_message(self, format: str, *args: Any) -> None:
        if os.environ.get("FINAI_QUIET") == "1":
            return
        super().log_message(format, *args)

    def _send_json(self, status: int, data: Any, extra_headers: dict[str, str] | None = None) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _client_ip(self) -> str:
        fwd = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        return fwd or (self.client_address[0] if self.client_address else "unknown")

    def _is_https_request(self) -> bool:
        return self.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def _request_origin_and_rpid(self) -> tuple[str, str]:
        host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "localhost").split(",")[0].strip()
        scheme = "https" if self._is_https_request() else "http"
        origin = f"{scheme}://{host}"
        rp_id = host.split(":", 1)[0].lower()
        return origin, rp_id

    def _build_session_cookie(self, token: str, clear: bool = False) -> str:
        parts = [
            f"{SESSION_COOKIE_NAME}={token}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
        ]
        if clear:
            parts.append("Max-Age=0")
        # Intentionally omit Max-Age when setting cookie so browsers/PWAs treat it
        # as an ephemeral session cookie that expires when the app is closed.
        if self._is_https_request():
            parts.append("Secure")
        return "; ".join(parts)

    def _is_unlocked(self, cfg: dict[str, Any]) -> bool:
        if not is_pin_enabled(cfg):
            return True
        token = extract_cookie(self.headers.get("Cookie", ""))
        return verify_session_token(token, cfg)

    def _require_unlocked(self, cfg: dict[str, Any]) -> bool:
        if self._is_unlocked(cfg):
            return True
        self._send_json(
            HTTPStatus.UNAUTHORIZED,
            {"error": "Ứng dụng đang khóa. Vui lòng nhập mã PIN để mở khóa.", "locked": True},
        )
        return False

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > MAX_BODY_BYTES:
            raise ValueError("Dữ liệu gửi lên quá lớn (tối đa 25MB).")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as e:
            raise ValueError("JSON không hợp lệ.") from e
        if not isinstance(parsed, dict):
            raise ValueError("Payload phải là một đối tượng JSON.")
        return parsed

    def _get_cfg_and_storage(self, strict: bool = False):
        cfg = load_config(self.config_path)
        storage = get_storage(cfg, sqlite_path=self.sqlite_path, strict=strict)
        return cfg, storage

    def _load_dashboard_payload(self, cfg: dict[str, Any], month: str, wallet_filter: str = "") -> dict[str, Any]:
        storage = get_storage(cfg, sqlite_path=self.sqlite_path)
        # Fetch transactions, budgets & wallets in parallel
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_tx = pool.submit(storage.list_transactions, None)
            f_bg = pool.submit(storage.list_budgets, month)
            f_wl = pool.submit(storage.list_wallets)
            all_txs = f_tx.result()
            budgets = f_bg.result()
            wallets = f_wl.result()
        warn_pct = int(cfg.get("budget_warn_percent") or 80)
        return compute_dashboard(
            all_txs,
            budgets,
            month,
            warn_percent=warn_pct,
            wallets=wallets,
            wallet_filter=wallet_filter,
        )

    def do_HEAD(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/api/health"):
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(HTTPStatus.OK)
        self.end_headers()

    def _serve_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/") or "index.html"
        target = (STATIC_DIR / clean).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            target = STATIC_DIR / "index.html"
        if not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Không tìm thấy tệp giao diện."})
            return

        content = target.read_bytes()
        mime, _ = mimetypes.guess_type(str(target))
        mime = mime or "application/octet-stream"
        if mime.startswith("text/") or mime in ("application/javascript", "application/json"):
            mime += "; charset=utf-8"

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        if target.name == "index.html":
            self.send_header("Cache-Control", "no-cache")
        else:
            self.send_header("Cache-Control", "public, max-age=300")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if not path.startswith("/api/"):
            self._serve_static(path)
            return

        try:
            if path == "/api/health":
                self._send_json(HTTPStatus.OK, {"ok": True, "time": datetime.now().isoformat()})
                return

            cfg = load_config(self.config_path)
            if path == "/api/auth/status":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "pin_enabled": is_pin_enabled(cfg),
                        "unlocked": self._is_unlocked(cfg),
                        "pin_env_managed": is_pin_env_managed(),
                    },
                )
                return

            if not self._require_unlocked(cfg):
                return

            if path == "/api/bootstrap":
                month = (qs.get("month") or [datetime.now(APP_TZ).strftime("%Y-%m")])[0].strip()
                wallet_filter = (qs.get("wallet") or [""])[0].strip()
                dash = self._load_dashboard_payload(cfg, month, wallet_filter=wallet_filter)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "config": get_public_config(cfg),
                        "categories": DEFAULT_CATEGORIES,
                        "wallets": dash.get("wallets", []),
                        "dashboard": dash,
                    },
                )
                return

            if path == "/api/wallets":
                _, storage = self._get_cfg_and_storage()
                self._send_json(HTTPStatus.OK, {"wallets": storage.list_wallets()})
                return

            if path == "/api/categories":
                self._send_json(HTTPStatus.OK, {"categories": DEFAULT_CATEGORIES})
                return

            if path == "/api/config":
                self._send_json(HTTPStatus.OK, {"config": get_public_config(cfg)})
                return

            if path == "/api/integrations":
                gs_file = INTEGRATIONS_DIR / "google_apps_script.gs"
                sb_file = INTEGRATIONS_DIR / "supabase_schema.sql"
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "google_apps_script": gs_file.read_text(encoding="utf-8") if gs_file.exists() else "",
                        "supabase_schema": sb_file.read_text(encoding="utf-8") if sb_file.exists() else "",
                    },
                )
                return

            if path == "/api/transactions":
                month = (qs.get("month") or [""])[0].strip() or None
                wallet_filter = (qs.get("wallet") or [""])[0].strip()
                _, storage = self._get_cfg_and_storage()
                txs = storage.list_transactions(month=month)
                if wallet_filter:
                    txs = [t for t in txs if (t.get("wallet") or "Ví cá nhân") == wallet_filter]
                self._send_json(HTTPStatus.OK, {"transactions": txs})
                return

            if path == "/api/budgets":
                month = (qs.get("month") or [datetime.now(APP_TZ).strftime("%Y-%m")])[0].strip()
                wallet_filter = (qs.get("wallet") or [""])[0].strip()
                _, storage = self._get_cfg_and_storage()
                budgets = [b for b in storage.list_budgets(month=month) if (b.get("wallet") or "") == wallet_filter]
                self._send_json(HTTPStatus.OK, {"month": month, "wallet": wallet_filter, "budgets": budgets})
                return

            if path == "/api/dashboard":
                month = (qs.get("month") or [datetime.now(APP_TZ).strftime("%Y-%m")])[0].strip()
                wallet_filter = (qs.get("wallet") or [""])[0].strip()
                dash = self._load_dashboard_payload(cfg, month, wallet_filter=wallet_filter)
                self._send_json(HTTPStatus.OK, dash)
                return

            if path == "/api/export/csv":
                month = (qs.get("month") or [""])[0].strip() or None
                wallet_filter = (qs.get("wallet") or [""])[0].strip()
                _, storage = self._get_cfg_and_storage()
                txs = storage.list_transactions(month=month)
                if wallet_filter:
                    txs = [t for t in txs if (t.get("wallet") or "Ví cá nhân") == wallet_filter]
                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow(
                    ["Ngày", "Ví", "Loại", "Danh mục", "Số tiền", "Mô tả", "Cửa hàng/Đối tác", "Nguồn nhập", "AI", "Ghi chú"]
                )
                for t in txs:
                    writer.writerow(
                        [
                            t["date"],
                            t.get("wallet", "Ví cá nhân"),
                            "Thu nhập" if t["type"] == "income" else "Chi tiêu",
                            t["category"],
                            t["amount"],
                            t["description"],
                            t.get("merchant", ""),
                            t.get("source", ""),
                            t.get("ai_provider", ""),
                            t.get("note", ""),
                        ]
                    )
                # UTF-8 with BOM so Vietnamese renders cleanly in Excel
                csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
                filename = f"finai-transactions-{month or 'all'}.csv"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(len(csv_bytes)))
                self.end_headers()
                self.wfile.write(csv_bytes)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint không tồn tại."})
        except (StorageError, AIError, ValueError) as e:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
        except Exception as e:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Lỗi máy chủ: {e}"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()
            cfg = load_config(self.config_path)

            if path == "/api/auth/unlock":
                if not is_pin_enabled(cfg):
                    self._send_json(HTTPStatus.OK, {"ok": True, "unlocked": True})
                    return
                ip = self._client_ip()
                allowed, retry_after = check_rate_limit(ip)
                if not allowed:
                    self._send_json(
                        HTTPStatus.TOO_MANY_REQUESTS,
                        {
                            "error": f"Bạn nhập sai quá nhiều lần. Vui lòng thử lại sau {retry_after} giây.",
                            "retry_after": retry_after,
                        },
                    )
                    return
                pin = str(body.get("pin") or "")
                if not verify_pin_against_config(pin, cfg):
                    rem = record_failed_attempt(ip)
                    msg = (
                        "Mã PIN không đúng. Tài khoản tạm khóa 60 giây."
                        if rem == 0
                        else f"Mã PIN không đúng (còn {rem} lần thử)."
                    )
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": msg, "locked": True})
                    return
                clear_failed_attempts(ip)
                token = create_session_token(cfg)
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "unlocked": True},
                    extra_headers={"Set-Cookie": self._build_session_cookie(token)},
                )
                return

            if path == "/api/auth/logout":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "unlocked": False},
                    extra_headers={"Set-Cookie": self._build_session_cookie("", clear=True)},
                )
                return

            if path == "/api/auth/webauthn/login-options":
                if not is_pin_enabled(cfg):
                    self._send_json(HTTPStatus.OK, {"ok": True, "unlocked": True})
                    return
                cert = str(body.get("cert") or "")
                rec = verify_biometric_cert(cfg, cert)
                _, rp_id = self._request_origin_and_rpid()
                if rec.get("rp_id") != rp_id:
                    raise ValueError("Chứng chỉ vân tay không thuộc tên miền hiện tại.")
                challenge = issue_webauthn_challenge("login", rp_id)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "challenge": challenge,
                        "rp_id": rp_id,
                        "credential_id": rec["credential_id"],
                    },
                )
                return

            if path == "/api/auth/webauthn/login-verify":
                if not is_pin_enabled(cfg):
                    self._send_json(HTTPStatus.OK, {"ok": True, "unlocked": True})
                    return
                ip = self._client_ip()
                allowed, retry_after = check_rate_limit(ip)
                if not allowed:
                    self._send_json(
                        HTTPStatus.TOO_MANY_REQUESTS,
                        {
                            "error": f"Thử sai quá nhiều lần. Vui lòng thử lại sau {retry_after} giây.",
                            "retry_after": retry_after,
                        },
                    )
                    return
                origin, rp_id = self._request_origin_and_rpid()
                try:
                    verify_webauthn_assertion(
                        config=cfg,
                        rp_id=rp_id,
                        expected_origin=origin,
                        cert_token=str(body.get("cert") or ""),
                        credential_id=str(body.get("credential_id") or ""),
                        client_data_b64=str(body.get("client_data") or ""),
                        auth_data_b64=str(body.get("auth_data") or ""),
                        signature_b64=str(body.get("signature") or ""),
                    )
                except ValueError as e:
                    record_failed_attempt(ip)
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": str(e), "locked": True})
                    return
                clear_failed_attempts(ip)
                token = create_session_token(cfg)
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "unlocked": True},
                    extra_headers={"Set-Cookie": self._build_session_cookie(token)},
                )
                return

            if not self._require_unlocked(cfg):
                return

            if path == "/api/auth/webauthn/register-options":
                if not is_pin_enabled(cfg):
                    raise ValueError("Hãy bật khóa mã PIN trước khi đăng ký mở khóa bằng Vân tay / Face ID.")
                _, rp_id = self._request_origin_and_rpid()
                challenge = issue_webauthn_challenge("register", rp_id)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "challenge": challenge,
                        "rp_id": rp_id,
                        "rp_name": "FinAI",
                        "user_id": b64url_encode(b"finai-owner-01"),
                        "user_name": "FinAI Owner",
                    },
                )
                return

            if path == "/api/auth/webauthn/register-verify":
                if not is_pin_enabled(cfg):
                    raise ValueError("Hãy bật khóa mã PIN trước khi đăng ký vân tay.")
                origin, rp_id = self._request_origin_and_rpid()
                res = verify_webauthn_registration(
                    config=cfg,
                    rp_id=rp_id,
                    expected_origin=origin,
                    credential_id=str(body.get("credential_id") or ""),
                    client_data_b64=str(body.get("client_data") or ""),
                    public_key_spki_b64=str(body.get("public_key_spki") or ""),
                    device_label=str(body.get("device_label") or ""),
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "message": "Đã bật mở khóa bằng Vân tay / Face ID cho thiết bị này!",
                        **res,
                    },
                )
                return

            if path == "/api/auth/pin":
                if is_pin_env_managed():
                    raise ValueError(
                        "Mã PIN đang được quản lý qua biến môi trường FINAI_PIN trên máy chủ Cloud. Hãy đổi trực tiếp trên Render/Railway."
                    )
                action = str(body.get("action") or "set").lower()
                if is_pin_enabled(cfg):
                    cur_pin = str(body.get("current_pin") or "")
                    if not verify_pin_against_config(cur_pin, cfg):
                        raise ValueError("Mã PIN hiện tại không chính xác.")

                if action == "disable":
                    updated = save_config({"pin_hash": "", "pin_salt": ""}, config_path=self.config_path)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "message": "Đã tắt khóa mã PIN.",
                            "config": get_public_config(updated),
                        },
                    )
                    return

                new_pin = validate_pin_format(str(body.get("new_pin") or ""))
                pin_hash, pin_salt = hash_pin(new_pin)
                updated = save_config({"pin_hash": pin_hash, "pin_salt": pin_salt}, config_path=self.config_path)
                token = create_session_token(updated)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "message": "Đã bật khóa mã PIN thành công!",
                        "config": get_public_config(updated),
                    },
                    extra_headers={"Set-Cookie": self._build_session_cookie(token)},
                )
                return

            if path == "/api/config":
                safe_updates = {k: v for k, v in body.items() if k not in INTERNAL_PIN_FIELDS}
                updated = save_config(safe_updates, config_path=self.config_path)
                clear_storage_cache()
                self._send_json(HTTPStatus.OK, {"ok": True, "config": get_public_config(updated)})
                return

            if path == "/api/ai/parse":
                cfg = load_config(self.config_path)
                storage = get_storage(cfg, sqlite_path=self.sqlite_path)
                input_type = str(body.get("input_type") or "text").lower()
                text = str(body.get("text") or "")
                media_base64 = str(body.get("media_base64") or "")
                media_mime = str(body.get("media_mime") or "")
                provider_override = body.get("provider") or None
                client_date = str(body.get("client_date") or "").strip()[:10] or None
                auto_save = bool(body.get("auto_save", cfg.get("auto_save_ai", True)))

                wallets = storage.list_wallets()
                wallet_names = [w["name"] for w in wallets] or ["Ví cá nhân", "Ví gia đình"]
                default_wallet = str(body.get("default_wallet") or "").strip() or wallet_names[0]

                result = parse_expense_with_ai(
                    config=cfg,
                    input_type=input_type,
                    text=text,
                    media_base64=media_base64,
                    media_mime=media_mime,
                    provider_override=provider_override,
                    today_str=client_date,
                    wallet_names=wallet_names,
                    default_wallet=default_wallet,
                )

                saved_items: list[dict[str, Any]] = []
                if auto_save and result.get("transactions"):
                    saved_items = storage.add_transactions(result["transactions"])
                result["auto_saved"] = bool(saved_items)
                result["saved_transactions"] = saved_items
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/wallets":
                _, storage = self._get_cfg_and_storage()
                saved = storage.upsert_wallet(body)
                self._send_json(HTTPStatus.OK, {"ok": True, "wallet": saved, "wallets": storage.list_wallets()})
                return

            if path == "/api/wallets/transfer":
                _, storage = self._get_cfg_and_storage()
                from_w = str(body.get("from_wallet") or "").strip()
                to_w = str(body.get("to_wallet") or "").strip()
                try:
                    amount = round(float(body.get("amount", 0)), 2)
                except (TypeError, ValueError):
                    amount = 0.0
                if not from_w or not to_w:
                    raise ValueError("Vui lòng chọn cả ví nguồn và ví đích.")
                if from_w == to_w:
                    raise ValueError("Ví nguồn và ví đích phải khác nhau.")
                if amount <= 0:
                    raise ValueError("Số tiền chuyển phải lớn hơn 0.")
                tx_date = str(body.get("date") or datetime.now(APP_TZ).strftime("%Y-%m-%d"))[:10]
                note = str(body.get("note") or "").strip()
                saved = storage.add_transactions(
                    [
                        {
                            "date": tx_date,
                            "type": "expense",
                            "amount": amount,
                            "category": "Chi tiêu khác",
                            "wallet": from_w,
                            "description": f"Chuyển sang {to_w}",
                            "merchant": to_w,
                            "source": "manual",
                            "note": note or f"Chuyển nội bộ từ {from_w} sang {to_w}",
                        },
                        {
                            "date": tx_date,
                            "type": "income",
                            "amount": amount,
                            "category": "Thu nhập khác",
                            "wallet": to_w,
                            "description": f"Nhận chuyển từ {from_w}",
                            "merchant": from_w,
                            "source": "manual",
                            "note": note or f"Nhận chuyển nội bộ từ {from_w}",
                        },
                    ]
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "message": f"Đã chuyển {round(amount):,} đ từ {from_w} sang {to_w}!".replace(",", "."),
                        "transactions": saved,
                    },
                )
                return

            if path == "/api/ai/test":
                cfg = load_config(self.config_path)
                provider = body.get("provider") or None
                res = test_ai_connection(cfg, provider_override=provider)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/transactions":
                _, storage = self._get_cfg_and_storage()
                items = body.get("transactions")
                if items is None:
                    items = [body]
                if not isinstance(items, list) or not items:
                    raise ValueError("Danh sách giao dịch không hợp lệ.")
                saved = storage.add_transactions(items)
                self._send_json(HTTPStatus.CREATED, {"ok": True, "transactions": saved})
                return

            if path == "/api/budgets":
                _, storage = self._get_cfg_and_storage()
                saved = storage.upsert_budget(body)
                self._send_json(HTTPStatus.OK, {"ok": True, "budget": saved})
                return

            if path == "/api/budgets/copy-prev":
                month = str(body.get("month") or datetime.now().strftime("%Y-%m"))[:7]
                prev = _prev_month(month)
                _, storage = self._get_cfg_and_storage()
                prev_budgets = storage.list_budgets(month=prev)
                if not prev_budgets:
                    raise ValueError(f"Tháng {prev} chưa có hạn mức ngân sách nào để sao chép.")
                copied = []
                for b in prev_budgets:
                    copied.append(
                        storage.upsert_budget(
                            {"month": month, "category": b["category"], "amount": b["amount"]}
                        )
                    )
                self._send_json(HTTPStatus.OK, {"ok": True, "copied": len(copied), "budgets": copied})
                return

            if path == "/api/storage/test":
                clear_storage_cache()
                _, storage = self._get_cfg_and_storage(strict=True)
                res = storage.test_connection()
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/storage/sync-local-to-cloud":
                cfg, target_storage = self._get_cfg_and_storage(strict=True)
                if cfg.get("storage_provider", "sqlite") == "sqlite":
                    raise ValueError("Hãy chọn Google Sheets hoặc Supabase trong Cài đặt trước khi đồng bộ lên Cloud.")
                local = SQLiteStorage(db_path=self.sqlite_path)
                local_txs = local.list_transactions()
                local_budgets = local.list_budgets()
                local_wallets = local.list_wallets()
                for w in local_wallets:
                    try:
                        target_storage.upsert_wallet(w)
                    except StorageError:
                        pass
                if local_txs:
                    target_storage.add_transactions(local_txs)
                for b in local_budgets:
                    target_storage.upsert_budget(b)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "message": f"Đã đồng bộ {len(local_wallets)} ví, {len(local_txs)} giao dịch và {len(local_budgets)} hạn mức lên {cfg.get('storage_provider')}.",
                    },
                )
                return

            if path == "/api/demo/seed":
                month = str(body.get("month") or datetime.now().strftime("%Y-%m"))[:7]
                _, storage = self._get_cfg_and_storage()
                txs, budgets = build_demo_data(month)
                storage.add_transactions(txs)
                for b in budgets:
                    storage.upsert_budget(b)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "message": f"Đã nạp {len(txs)} giao dịch mẫu & {len(budgets)} hạn mức ngân sách cho tháng {month}.",
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint không tồn tại."})
        except (StorageError, AIError, ValueError) as e:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
        except Exception as e:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Lỗi máy chủ: {e}"})

    def do_PUT(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            cfg = load_config(self.config_path)
            if not self._require_unlocked(cfg):
                return
            body = self._read_json_body()
            if path.startswith("/api/transactions/"):
                tx_id = urllib.parse.unquote(path[len("/api/transactions/") :])
                _, storage = self._get_cfg_and_storage()
                updated = storage.update_transaction(tx_id, body)
                self._send_json(HTTPStatus.OK, {"ok": True, "transaction": updated})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint không tồn tại."})
        except (StorageError, ValueError) as e:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
        except Exception as e:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Lỗi máy chủ: {e}"})

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            cfg = load_config(self.config_path)
            if not self._require_unlocked(cfg):
                return
            if path.startswith("/api/transactions/"):
                tx_id = urllib.parse.unquote(path[len("/api/transactions/") :])
                _, storage = self._get_cfg_and_storage()
                deleted = storage.delete_transaction(tx_id)
                self._send_json(HTTPStatus.OK, {"ok": True, "deleted": deleted})
                return

            if path.startswith("/api/wallets/"):
                wallet_id = urllib.parse.unquote(path[len("/api/wallets/") :])
                _, storage = self._get_cfg_and_storage()
                deleted = storage.delete_wallet(wallet_id)
                self._send_json(HTTPStatus.OK, {"ok": True, "deleted": deleted, "wallets": storage.list_wallets()})
                return

            if path == "/api/budgets":
                month = (qs.get("month") or [""])[0].strip()
                category = (qs.get("category") or [""])[0].strip()
                wallet = (qs.get("wallet") or [""])[0].strip()
                if not month or not category:
                    raise ValueError("Thiếu tham số month hoặc category.")
                _, storage = self._get_cfg_and_storage()
                deleted = storage.delete_budget(month, category, wallet=wallet)
                self._send_json(HTTPStatus.OK, {"ok": True, "deleted": deleted})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint không tồn tại."})
        except (StorageError, ValueError) as e:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
        except Exception as e:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Lỗi máy chủ: {e}"})


def run_server(host: str = "127.0.0.1", port: int = 8787) -> None:
    server = ThreadingHTTPServer((host, port), FinanceRequestHandler)
    print(f"FinAI Server dang chay tai: http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDa dung FinAI Server.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    cloud_port = os.environ.get("PORT")
    host_arg = os.environ.get("FINAI_HOST") or ("0.0.0.0" if cloud_port else "127.0.0.1")
    port_arg = int(cloud_port or os.environ.get("FINAI_PORT") or (sys.argv[1] if len(sys.argv) > 1 else "8787"))
    run_server(host=host_arg, port=port_arg)

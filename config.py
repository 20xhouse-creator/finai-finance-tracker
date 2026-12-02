"""Configuration and default taxonomy for FinAI Personal Finance Tracker."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("FINAI_DATA_DIR") or (BASE_DIR / "data"))
CONFIG_PATH = DATA_DIR / "config.json"
SQLITE_PATH = DATA_DIR / "finance.db"

DEFAULT_CATEGORIES: list[dict[str, str]] = [
    {"id": "an-uong", "name": "Ăn uống", "type": "expense", "icon": "🍜", "color": "#f97316"},
    {"id": "di-chuyen", "name": "Di chuyển", "type": "expense", "icon": "🛵", "color": "#06b6d4"},
    {"id": "mua-sam", "name": "Mua sắm", "type": "expense", "icon": "🛍️", "color": "#ec4899"},
    {"id": "nha-cua", "name": "Nhà cửa", "type": "expense", "icon": "🏠", "color": "#8b5cf6"},
    {"id": "hoa-don", "name": "Hóa đơn & Tiện ích", "type": "expense", "icon": "⚡", "color": "#eab308"},
    {"id": "giai-tri", "name": "Giải trí", "type": "expense", "icon": "🎬", "color": "#6366f1"},
    {"id": "suc-khoe", "name": "Sức khỏe", "type": "expense", "icon": "💊", "color": "#ef4444"},
    {"id": "giao-duc", "name": "Giáo dục", "type": "expense", "icon": "📚", "color": "#3b82f6"},
    {"id": "gia-dinh", "name": "Gia đình & Quà tặng", "type": "expense", "icon": "🎁", "color": "#f43f5e"},
    {"id": "chi-khac", "name": "Chi tiêu khác", "type": "expense", "icon": "📦", "color": "#64748b"},
    {"id": "luong", "name": "Lương", "type": "income", "icon": "💼", "color": "#10b981"},
    {"id": "thuong", "name": "Thưởng & Hoa hồng", "type": "income", "icon": "🏆", "color": "#22c55e"},
    {"id": "dau-tu", "name": "Đầu tư & Kinh doanh", "type": "income", "icon": "📈", "color": "#14b8a6"},
    {"id": "thu-khac", "name": "Thu nhập khác", "type": "income", "icon": "💰", "color": "#84cc16"},
]

DEFAULT_WALLETS: list[dict[str, Any]] = [
    {
        "id": "vi-ca-nhan",
        "name": "Ví cá nhân",
        "icon": "👤",
        "color": "#4f46e5",
        "initial_balance": 0.0,
        "note": "Chi tiêu & thu nhập cá nhân hằng ngày",
    },
    {
        "id": "vi-gia-dinh",
        "name": "Ví gia đình",
        "icon": "🏠",
        "color": "#10b981",
        "initial_balance": 0.0,
        "note": "Quỹ sinh hoạt chung, hóa đơn, mua sắm gia đình",
    },
]

DEFAULT_CONFIG: dict[str, Any] = {
    "ai_provider": "gemini",  # "gemini" | "openai"
    "gemini_api_key": "",
    "gemini_model": "gemini-4-hydrogen",
    "openai_api_key": "",
    "openai_model": "gpt-4o-mini",
    "openai_whisper_model": "whisper-1",
    "storage_provider": "sqlite",  # "sqlite" | "google_sheets" | "supabase"
    "google_sheets_url": "",
    "google_sheets_token": "",
    "supabase_url": "",
    "supabase_anon_key": "",
    "currency": "VND",
    "auto_save_ai": True,
    "budget_warn_percent": 80,
    "pin_hash": "",
    "pin_salt": "",
}

SECRET_FIELDS = (
    "gemini_api_key",
    "openai_api_key",
    "google_sheets_token",
    "supabase_anon_key",
)

INTERNAL_PIN_FIELDS = ("pin_hash", "pin_salt")


def ensure_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or CONFIG_PATH
    ensure_data_dir()
    cfg = dict(DEFAULT_CONFIG)

    # First apply cloud environment defaults (helpful on ephemeral hosts like Render/Railway)
    env_defaults = {
        "ai_provider": "AI_PROVIDER",
        "gemini_model": "GEMINI_MODEL",
        "openai_model": "OPENAI_MODEL",
        "storage_provider": "STORAGE_PROVIDER",
        "currency": "FINAI_CURRENCY",
    }
    for field, env_name in env_defaults.items():
        if os.environ.get(env_name):
            cfg[field] = os.environ[env_name].strip()

    if os.environ.get("BUDGET_WARN_PERCENT"):
        try:
            cfg["budget_warn_percent"] = int(os.environ["BUDGET_WARN_PERCENT"])
        except ValueError:
            pass

    if path.exists():
        try:
            with path.open("r", encoding="utf-8") as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                cfg.update(stored)
        except (OSError, json.JSONDecodeError):
            pass

    # Allow environment variables as fallback when key/url is empty in config.json
    env_fallbacks = {
        "gemini_api_key": "GEMINI_API_KEY",
        "openai_api_key": "OPENAI_API_KEY",
        "google_sheets_url": "GOOGLE_SHEETS_WEBAPP_URL",
        "google_sheets_token": "GOOGLE_SHEETS_TOKEN",
        "supabase_url": "SUPABASE_URL",
        "supabase_anon_key": "SUPABASE_ANON_KEY",
    }
    for field, env_name in env_fallbacks.items():
        if not cfg.get(field) and os.environ.get(env_name):
            cfg[field] = os.environ[env_name].strip()

    # Auto-select cloud storage if configured via env and no local storage override was saved
    if not path.exists() and not os.environ.get("STORAGE_PROVIDER"):
        if cfg.get("supabase_url") and cfg.get("supabase_anon_key"):
            cfg["storage_provider"] = "supabase"
        elif cfg.get("google_sheets_url"):
            cfg["storage_provider"] = "google_sheets"

    # Auto-upgrade deprecated Gemini 1.5 / 2.0 / 2.5 models to gemini-4-hydrogen
    gm = str(cfg.get("gemini_model") or "").strip()
    if not gm or gm.startswith(("gemini-1.5", "gemini-2.0", "gemini-2.5")):
        cfg["gemini_model"] = "gemini-4-hydrogen"

    return cfg


def save_config(updates: dict[str, Any], config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or CONFIG_PATH
    ensure_data_dir()
    current = load_config(path)

    for key, value in updates.items():
        if key not in DEFAULT_CONFIG:
            continue
        # Never allow direct overwrite of pin_hash/pin_salt via generic config update unless explicitly internal
        if key in SECRET_FIELDS and value == "__KEEP__":
            continue
        if isinstance(value, str):
            current[key] = value.strip()
        else:
            current[key] = value

    with path.open("w", encoding="utf-8") as f:
        json.dump(current, f, ensure_ascii=False, indent=2)
    return current


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"


def get_public_config(config: dict[str, Any]) -> dict[str, Any]:
    """Return config safe to expose to the frontend (masks secrets & hides PIN hashes)."""
    out = dict(config)
    for field in SECRET_FIELDS:
        raw = str(config.get(field) or "")
        out[f"{field}_set"] = bool(raw)
        out[f"{field}_masked"] = mask_secret(raw)
        out[field] = ""

    env_pin = bool(os.environ.get("FINAI_PIN", "").strip())
    out["pin_enabled"] = env_pin or bool(config.get("pin_hash") and config.get("pin_salt"))
    out["pin_env_managed"] = env_pin
    for field in INTERNAL_PIN_FIELDS:
        out.pop(field, None)
    return out


def get_category_names(tx_type: str | None = None) -> list[str]:
    if tx_type:
        return [c["name"] for c in DEFAULT_CATEGORIES if c["type"] == tx_type]
    return [c["name"] for c in DEFAULT_CATEGORIES]

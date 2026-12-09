import os
from datetime import datetime, timedelta, timezone

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
BASE_URL = (os.getenv("BASE_URL", "").strip() or os.getenv("RENDER_EXTERNAL_URL", "").strip()).rstrip("/")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip() or "sqlite:///data.db"
import hashlib as _h
_ws = os.getenv("WEBHOOK_SECRET", "").strip()
# Telegram faqat A-Z a-z 0-9 _ - belgilarini qabul qiladi: boshqacha bo'lsa xeshdan olamiz
WEBHOOK_SECRET = _ws if _ws and all(ch.isalnum() or ch in "_-" for ch in _ws) and len(_ws) <= 256 else (
    _h.sha256((_ws or BOT_TOKEN).encode()).hexdigest() if (_ws or BOT_TOKEN) else "")
CRON_KEY = os.getenv("CRON_KEY", "").strip()
REMIND_HOUR = int(os.getenv("REMIND_HOUR", "19"))
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.strip().lstrip("-").isdigit()}

TASHKENT = timezone(timedelta(hours=5))


def now_tashkent() -> datetime:
    return datetime.now(TASHKENT)


def today_key(dt: datetime | None = None) -> str:
    """Mini-ilova bilan bir xil format: 2026-12-9 (nolsiz)."""
    d = dt or now_tashkent()
    return f"{d.year}-{d.month}-{d.day}"


def webapp_url() -> str:
    return f"{BASE_URL}/app/" if BASE_URL else ""

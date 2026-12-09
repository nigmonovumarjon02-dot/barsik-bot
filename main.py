import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import Update
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse

import config
from auth import AuthError, check_init_data
from bot import make, open_kb, setup_bot
from db import Session, User, engine, get_or_create, init_db, load_state, users_to_remind

log = logging.getLogger("barsik")
logging.basicConfig(level=logging.INFO)
INDEX = Path(__file__).resolve().parent / "index.html"
MAX_STATE = 20_000

bot, dp = make() if config.BOT_TOKEN else (None, None)
_polling: asyncio.Task | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _polling
    init_db()
    if bot:
        try:
            await setup_bot(bot)
            if config.BASE_URL:
                await bot.set_webhook(f"{config.BASE_URL}/webhook", secret_token=config.WEBHOOK_SECRET or None,
                                      drop_pending_updates=False, allowed_updates=["message", "callback_query"])
                log.info("Webhook o'rnatildi")
            else:
                await bot.delete_webhook()
                _polling = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
                log.info("BASE_URL yo'q — polling rejimi (faqat sinash uchun)")
        except Exception:
            log.exception("Botni sozlashda xato")
    else:
        log.warning("BOT_TOKEN berilmagan — faqat mini-ilova ishlaydi")
    yield
    if _polling:
        _polling.cancel()
    if bot:
        await bot.session.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/app/")
def webapp():
    return FileResponse(INDEX, media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/app")
def webapp_noslash():
    return RedirectResponse("/app/")


@app.get("/")
def root():
    return RedirectResponse("/app/")


@app.get("/health")
def health():
    return PlainTextResponse("ok")


@app.post("/webhook")
async def webhook(request: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    if not bot:
        raise HTTPException(503)
    if config.WEBHOOK_SECRET and x_telegram_bot_api_secret_token != config.WEBHOOK_SECRET:
        raise HTTPException(403)
    data = await request.json()
    await dp.feed_update(bot, Update.model_validate(data, context={"bot": bot}))
    return {"ok": True}


def _user(init_data: str | None) -> dict:
    try:
        tu = check_init_data(init_data or "", config.BOT_TOKEN)
    except AuthError as e:
        raise HTTPException(401, str(e))
    with Session(engine) as s:
        u = s.get(User, tu["id"])
        if u is None or u.status != "approved":
            raise HTTPException(403, "ruxsat yo'q")
    return tu


@app.get("/api/state")
def get_state(x_init_data: str | None = Header(default=None)):
    tu = _user(x_init_data)
    with Session(engine) as s, s.begin():
        u = get_or_create(s, tu["id"], tu.get("first_name", ""))
        return {"state": load_state(u), "name": u.name}


@app.put("/api/state")
async def put_state(request: Request, x_init_data: str | None = Header(default=None)):
    tu = _user(x_init_data)
    raw = await request.body()
    if len(raw) > MAX_STATE:
        raise HTTPException(413, "juda katta")
    try:
        st = json.loads(raw).get("state")
    except (ValueError, AttributeError):
        raise HTTPException(400, "JSON noto'g'ri")
    if not isinstance(st, dict):
        raise HTTPException(400, "state yo'q")
    with Session(engine) as s, s.begin():
        u = get_or_create(s, tu["id"], tu.get("first_name", ""))
        old = load_state(u)
        if isinstance(old.get("last"), (int, float)) and isinstance(st.get("last"), (int, float)) and st["last"] < old["last"]:
            return {"ok": True, "stale": True}
        u.state = json.dumps(st, ensure_ascii=False)
        if st.get("lastDay") == config.today_key():
            u.last_active = config.today_key()
    return {"ok": True}


REMIND = ("<b>Барсик проголода́лся!</b>\n"
          "Барсик och qoldi — 5 ta savolga javob berib, uni boqing. Bugungi 15 ta so'z ham kutyapti.")


@app.post("/cron/remind")
async def remind(key: str = "", x_cron_key: str | None = Header(default=None)):
    if not config.CRON_KEY or (x_cron_key or key) != config.CRON_KEY:
        raise HTTPException(403)
    if not bot:
        raise HTTPException(503)
    now = config.now_tashkent()
    if now.hour < config.REMIND_HOUR:
        return {"sent": 0, "note": f"hali erta, eslatma soat {config.REMIND_HOUR}:00 dan keyin"}
    today = config.today_key(now)
    with Session(engine) as s:
        ids = [u.tg_id for u in users_to_remind(s, today)]
    sent = 0
    for uid in ids:
        try:
            await bot.send_message(uid, REMIND, reply_markup=open_kb("Барсикни боқиш"))
            sent += 1
            flag = {"reminded": today}
        except TelegramForbiddenError:
            flag = {"blocked": True}
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            continue
        except Exception:
            log.exception("Eslatma yuborilmadi: %s", uid)
            continue
        with Session(engine) as s, s.begin():
            u = s.get(User, uid)
            for k, v in flag.items():
                setattr(u, k, v)
        await asyncio.sleep(0.05)
    return {"sent": sent, "users": len(ids)}

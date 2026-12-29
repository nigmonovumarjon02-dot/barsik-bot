import asyncio
import json
import time
from collections import OrderedDict
from datetime import timedelta
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import Update
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response

import config
from auth import AuthError, check_init_data
from bot import apply_decision, esc, is_admin, make, open_kb, setup_bot
from sqlalchemy import select

from db import Seen, Session, User, Voice, Word, engine, get_or_create, init_db, load_state, users_to_remind

try:  # Inkassa bot — alohida token bilan; xato bo'lsa Barsik baribir ishlaydi
    import hashlib
    from inkassa import bot as ink
    from inkassa import store as ink_store
except Exception:  # pragma: no cover
    ink = None
    logging.getLogger("barsik").exception("Inkassa modulini yuklab bo'lmadi")

log = logging.getLogger("barsik")
logging.basicConfig(level=logging.INFO)
INDEX = Path(__file__).resolve().parent / "index.html"
MAX_STATE = 60_000

bot, dp = make() if config.BOT_TOKEN else (None, None)
_polling: asyncio.Task | None = None
BOT_USERNAME = ""


async def keep_awake() -> None:
    """Bepul Render 15 daqiqa so'rov bo'lmasa uxlaydi. Server o'zining tashqi manziliga
    har daqiqada murojaat qilib turadi — shunda u uxlamaydi."""
    import aiohttp
    url = f"{config.BASE_URL}/health"
    while True:
        await asyncio.sleep(60)
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as cs:
                async with cs.get(url) as r:
                    await r.read()
        except Exception as e:
            log.warning("keep-awake xato: %s", e)


def inkassa_secret() -> str:
    return hashlib.sha256(("inkassa:" + ink.TOKEN).encode()).hexdigest() if ink and ink.TOKEN else ""


async def inkassa_start() -> asyncio.Task | None:
    """Inkassa botni ulaydi. Har qanday xato shu yerda qoladi — Barsik'ka ta'sir qilmaydi."""
    if not ink or not ink.TOKEN:
        return None
    try:
        ink_store.init()
        b = ink.make()
        if config.BASE_URL:
            await b.set_webhook(f"{config.BASE_URL}/inkassa/webhook", secret_token=inkassa_secret(),
                                drop_pending_updates=False, allowed_updates=ink.ALLOWED_UPDATES)
            log.info("Inkassa webhook o'rnatildi")
            try:
                await ink.menyu_tugmasi(config.BASE_URL)
            except Exception:
                log.exception("Inkassa menyu tugmasi")
            return None
        await b.delete_webhook()
        log.info("Inkassa: polling rejimi (faqat sinash uchun)")
        return asyncio.create_task(ink.dp.start_polling(b, handle_signals=False,
                                                        allowed_updates=ink.ALLOWED_UPDATES))
    except Exception:
        log.exception("Inkassa botni sozlashda xato")
        return None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _polling
    init_db()
    awake = asyncio.create_task(keep_awake()) if config.BASE_URL.startswith("https://") else None
    if bot:
        try:
            global BOT_USERNAME
            await setup_bot(bot)
            BOT_USERNAME = (await bot.get_me()).username or ""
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
    ink_polling = await inkassa_start()
    yield
    if ink_polling:
        ink_polling.cancel()
    if ink and ink.bot:
        await ink.bot.session.close()
    if awake:
        awake.cancel()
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


if ink:
    try:
        from inkassa.webapp import router as ink_router
        app.include_router(ink_router)
    except Exception:
        log.exception("Inkassa mini-ilovasini ulab bo'lmadi")


@app.post("/inkassa/webhook")
async def inkassa_webhook(request: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    if not ink or not ink.bot:
        raise HTTPException(503)
    if x_telegram_bot_api_secret_token != inkassa_secret():
        raise HTTPException(403)
    try:
        data = await request.json()
        await ink.dp.feed_update(ink.bot, Update.model_validate(data, context={"bot": ink.bot}))
    except Exception:
        log.exception("Inkassa update xatosi")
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


def _admin(init_data: str | None) -> dict:
    tu = _user(init_data)
    if not is_admin(tu["id"]):
        raise HTTPException(403, "faqat admin")
    return tu


def mark_seen(uid: int, off: bool = False) -> None:
    try:
        with Session(engine) as s, s.begin():
            r = s.get(Seen, uid)
            if r is None:
                s.add(Seen(tg_id=uid, ts=int(time.time()), off=off))
            else:
                r.ts, r.off = int(time.time()), off
    except Exception:
        log.exception("seen xatosi")


@app.post("/api/ping")
async def ping(request: Request, x_init_data: str | None = Header(default=None)):
    tu = _user(x_init_data)
    try:
        off = bool((await request.json()).get("off"))
    except Exception:
        off = False
    mark_seen(tu["id"], off)
    return {"ok": True}


@app.get("/api/state")
def get_state(x_init_data: str | None = Header(default=None)):
    tu = _user(x_init_data)
    mark_seen(tu["id"])
    with Session(engine) as s, s.begin():
        u = get_or_create(s, tu["id"], tu.get("first_name", ""))
        words = [w.as_dict() for w in s.scalars(select(Word).order_by(Word.id))]
        return {"state": load_state(u), "name": u.full_name or u.name, "id": u.tg_id, "admin": is_admin(u.tg_id),
                "bot": BOT_USERNAME, "words": words}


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


REMIND = ("<b>Bugun rus tilini o'rganamizmi?</b> 📚\n"
          "Bugungi mavzuda 2 daqiqa gapiring yoki bitta test ishlang. Har kungi kichik qadam katta natija beradi. Начнём?")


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
            await bot.send_message(uid, REMIND, reply_markup=open_kb("📝 Mashqni boshlash"))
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


# ---------- do'stlar va reyting ----------
def week_key(now=None) -> str:
    d = now or config.now_tashkent()
    return config.today_key(d - timedelta(days=d.weekday()))


def _yesterday() -> str:
    return config.today_key(config.now_tashkent() - timedelta(days=1))


def _last_save(u: User) -> int:
    """Ilova progressni oxirgi saqlagan vaqt (state.last, ms) — onlayn jadvalidan oldingi kirishlar uchun."""
    v = load_state(u).get("last")
    return int(v / 1000) if isinstance(v, (int, float)) and v > 1e12 else 0


def summary(u: User) -> dict:
    st = load_state(u)
    num = lambda v: v if isinstance(v, (int, float)) else 0
    lv = st.get("lv") if isinstance(st.get("lv"), dict) else {}
    streak = int(num(st.get("streak"))) if st.get("lastDay") in (config.today_key(), _yesterday()) else 0
    wear = st.get("wear") if isinstance(st.get("wear"), str) else None
    return {"id": u.tg_id, "name": (u.full_name or u.name or "—")[:40], "g": num(st.get("g")), "wear": wear,
            "xp": int(num(st.get("xp"))), "wxp": int(num(st.get("wxp"))) if st.get("wk") == week_key() else 0,
            "streak": streak, "learned": sum(1 for v in lv.values() if num(v) >= 4),
            "today": u.last_active == config.today_key()}


@app.get("/api/friends")
def friends(x_init_data: str | None = Header(default=None)):
    tu = _user(x_init_data)
    with Session(engine) as s:
        us = s.scalars(select(User).where(User.status == "approved")).all()
        return {"me": tu["id"], "week": week_key(), "users": [summary(u) for u in us]}


_nudged: dict[tuple, str] = {}


@app.post("/api/nudge")
async def nudge(request: Request, x_init_data: str | None = Header(default=None)):
    tu = _user(x_init_data)
    try:
        to = int((await request.json()).get("to"))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(400, "kimga?")
    if to == tu["id"]:
        raise HTTPException(400, "o'zingizga emas")
    today = config.today_key()
    if _nudged.get((tu["id"], to)) == today:
        return {"ok": False, "note": "Bugun allaqachon chaqirgansiz"}
    with Session(engine) as s:
        me, fr = s.get(User, tu["id"]), s.get(User, to)
        if not fr or fr.status != "approved":
            raise HTTPException(404, "topilmadi")
        who = me.full_name or me.name
    if not bot:
        raise HTTPException(503)
    try:
        await bot.send_message(to, f"👋 <b>{esc(who)}</b> sizni rus tili mashqiga chaqiryapti!\n"
                                   "Keling, bugun ham birga rus tilini o'rganamiz! 💪",
                               reply_markup=open_kb())
    except Exception:
        return {"ok": False, "note": "Xabar yetib bormadi"}
    _nudged[(tu["id"], to)] = today
    return {"ok": True}


# ---------- talaffuz: ruscha ovoz (TTS) ----------
_tts: "OrderedDict[str, bytes]" = OrderedDict()
TTS_URL = "https://translate.google.com/translate_tts"


async def fetch_tts(t: str) -> bytes:
    import aiohttp
    params = {"ie": "UTF-8", "tl": "ru", "client": "tw-ob", "q": t}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as cs:
        async with cs.get(TTS_URL, params=params, headers={"User-Agent": "Mozilla/5.0"}) as r:
            if r.status != 200:
                raise HTTPException(502, "ovoz olinmadi")
            return await r.read()


@app.get("/api/tts")
async def tts(t: str = "", x_init_data: str | None = Header(default=None)):
    _user(x_init_data)
    t = " ".join(t.replace("\u0301", "").split())[:200]
    if not t:
        raise HTTPException(400, "matn yo'q")
    if t not in _tts:
        data = await fetch_tts(t)
        _tts[t] = data
        while len(_tts) > 400:
            _tts.popitem(last=False)
    _tts.move_to_end(t)
    return Response(_tts[t], media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=86400"})


# ---------- admin panel ----------
@app.get("/api/admin/users")
def admin_users(x_init_data: str | None = Header(default=None)):
    _admin(x_init_data)
    today, wk_ago = config.today_key(), config.now_tashkent() - timedelta(days=7)
    week_days = {config.today_key(wk_ago + timedelta(days=i)) for i in range(1, 8)}
    with Session(engine) as s:
        us = s.scalars(select(User).order_by(User.created.desc())).all()
        names = {u.tg_id: (u.full_name or u.name) for u in us}
        seen = {r.tg_id: r for r in s.scalars(select(Seen))}
        now = int(time.time())
        rows = []
        for u in us:
            sm = summary(u)
            rows.append({"id": u.tg_id, "name": u.full_name or u.name, "tg": u.name, "username": u.username,
                         "phone": u.phone, "status": u.status, "last": u.last_active, "blocked": u.blocked,
                         "created": u.created.strftime("%d.%m.%Y") if u.created else "", "ref": names.get(u.ref, ""),
                         "xp": sm["xp"], "learned": sm["learned"], "streak": sm["streak"], "g": sm["g"],
                         "seen": max(seen[u.tg_id].ts if u.tg_id in seen else 0, _last_save(u)),
                         "online": u.tg_id in seen and not seen[u.tg_id].off and now - seen[u.tg_id].ts < 75})
    ap = [r for r in rows if r["status"] == "approved"]
    stats = {"total": len(rows), "approved": len(ap), "pending": sum(r["status"] == "pending" for r in rows),
             "today": sum(r["last"] == today for r in ap), "week": sum(r["last"] in week_days for r in ap),
             "learned": round(sum(r["learned"] for r in ap) / len(ap)) if ap else 0,
             "online": sum(r["online"] for r in rows)}
    return {"stats": stats, "users": rows}


@app.post("/api/admin/user")
async def admin_user(request: Request, x_init_data: str | None = Header(default=None)):
    _admin(x_init_data)
    try:
        b = await request.json()
        uid, act = int(b.get("id")), b.get("action")
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(400, "noto'g'ri so'rov")
    if act not in ("approve", "reject"):
        raise HTTPException(400, "amal noma'lum")
    if not bot:
        with Session(engine) as s, s.begin():
            u = s.get(User, uid)
            if not u:
                raise HTTPException(404)
            u.status = "approved" if act == "approve" else "rejected"
        return {"ok": True}
    if not await apply_decision(bot, uid, act == "approve"):
        raise HTTPException(404, "topilmadi")
    return {"ok": True}


@app.post("/api/admin/broadcast")
async def broadcast(request: Request, x_init_data: str | None = Header(default=None)):
    _admin(x_init_data)
    try:
        msg = str((await request.json()).get("text", "")).strip()
    except (ValueError, AttributeError):
        raise HTTPException(400)
    if not msg or len(msg) > 2000:
        raise HTTPException(400, "matn 1–2000 belgi bo'lsin")
    if not bot:
        raise HTTPException(503)
    with Session(engine) as s:
        ids = [u.tg_id for u in s.scalars(select(User).where(User.status == "approved", User.blocked.is_(False)))]
    sent = 0
    for uid in ids:
        try:
            await bot.send_message(uid, "📣 " + esc(msg), reply_markup=open_kb())
            sent += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
        except Exception:
            pass
        await asyncio.sleep(0.05)
    return {"sent": sent, "users": len(ids)}


def _clean(b: dict, k: str, n: int) -> str:
    return " ".join(str(b.get(k, "") or "").split())[:n]


@app.post("/api/admin/words")
async def add_word(request: Request, x_init_data: str | None = Header(default=None)):
    _admin(x_init_data)
    try:
        b = await request.json()
        assert isinstance(b, dict)
    except (ValueError, AssertionError):
        raise HTTPException(400)
    ru, uz = _clean(b, "ru", 200), _clean(b, "uz", 200)
    if not ru or not uz:
        raise HTTPException(400, "ruscha va o'zbekcha kerak")
    with Session(engine) as s, s.begin():
        w = Word(ru=ru, uz=uz, g=_clean(b, "g", 60), e1=_clean(b, "e1", 300), t1=_clean(b, "t1", 300),
                 e2=_clean(b, "e2", 300), t2=_clean(b, "t2", 300))
        s.add(w)
        s.flush()
        return w.as_dict()


@app.delete("/api/admin/words/{wid}")
def del_word(wid: int, x_init_data: str | None = Header(default=None)):
    _admin(x_init_data)
    with Session(engine) as s, s.begin():
        w = s.get(Word, wid)
        if not w:
            raise HTTPException(404)
        s.delete(w)
    return {"ok": True}


# ---------- kunlik mavzu: ovozli javob ----------
MAX_VOICE = 8 * 1024 * 1024


def to_ogg(raw: bytes) -> bytes | None:
    """Istalgan audio (webm/mp4/wav) -> OGG Opus (Telegram ovozli xabari formati)."""
    import subprocess
    import tempfile
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        log.exception("ffmpeg topilmadi")
        return None
    with tempfile.TemporaryDirectory() as d:
        src, dst = f"{d}/in", f"{d}/out.ogg"
        with open(src, "wb") as f:
            f.write(raw)
        r = subprocess.run([exe, "-y", "-loglevel", "error", "-i", src, "-vn", "-ac", "1", "-ar", "48000",
                            "-c:a", "libopus", "-b:a", "32k", "-t", "300", dst], capture_output=True, timeout=120)
        if r.returncode != 0:
            log.warning("ffmpeg xato: %s", r.stderr[-300:])
            return None
        with open(dst, "rb") as f:
            return f.read()


@app.post("/api/voice")
async def post_voice(request: Request, x_init_data: str | None = Header(default=None),
                     x_topic: str | None = Header(default=None), x_dur: str | None = Header(default=None)):
    tu = _user(x_init_data)
    if not bot:
        raise HTTPException(503)
    raw = await request.body()
    if not raw or len(raw) < 500:
        raise HTTPException(400, "ovoz yo'q")
    if len(raw) > MAX_VOICE:
        raise HTTPException(413, "juda katta")
    from urllib.parse import unquote
    topic = " ".join(unquote(x_topic or "").split())[:300]
    try:
        dur = max(0, min(600, int(float(x_dur or 0))))
    except ValueError:
        dur = 0
    ogg = await asyncio.to_thread(to_ogg, raw)
    if not ogg:
        raise HTTPException(422, "ovozni o'qib bo'lmadi")
    from aiogram.types import BufferedInputFile
    with Session(engine) as s:
        u = s.get(User, tu["id"])
        who = (u.full_name or u.name) if u else tu.get("first_name", "")
    mm = f"{dur // 60}:{dur % 60:02d}"
    try:
        m = await bot.send_voice(tu["id"], BufferedInputFile(ogg, "javob.ogg"), duration=dur or None,
                                 caption=f"🎙 Ваша запись · {mm}\n<b>{esc(topic)}</b>")
    except Exception:
        log.exception("ovoz yuborilmadi")
        raise HTTPException(502, "Telegram'ga yuborib bo'lmadi")
    fid = m.voice.file_id
    for aid in config.ADMIN_IDS:
        if aid == tu["id"]:
            continue
        try:
            await bot.send_voice(aid, fid, caption=f"🎙 <b>{esc(who)}</b> · {mm}\n{esc(topic)}")
        except Exception:
            pass
    with Session(engine) as s, s.begin():
        v = Voice(tg_id=tu["id"], day=config.today_key(), topic=topic, dur=dur, file_id=fid)
        s.add(v)
        s.flush()
        return {"ok": True, "id": v.id, "day": v.day, "dur": dur, "topic": topic}


@app.get("/api/voices")
def list_voices(x_init_data: str | None = Header(default=None)):
    tu = _user(x_init_data)
    with Session(engine) as s:
        vs = s.scalars(select(Voice).where(Voice.tg_id == tu["id"]).order_by(Voice.id.desc()).limit(60)).all()
        return {"voices": [{"id": v.id, "day": v.day, "topic": v.topic, "dur": v.dur} for v in vs]}


_vcache: "OrderedDict[int, bytes]" = OrderedDict()


@app.get("/api/voice/{vid}")
async def get_voice(vid: int, x_init_data: str | None = Header(default=None)):
    tu = _user(x_init_data)
    with Session(engine) as s:
        v = s.get(Voice, vid)
        if not v or (v.tg_id != tu["id"] and not is_admin(tu["id"])):
            raise HTTPException(404)
        fid = v.file_id
    if vid not in _vcache:
        if not bot:
            raise HTTPException(503)
        import io
        buf = io.BytesIO()
        f = await bot.get_file(fid)
        await bot.download_file(f.file_path, buf)
        _vcache[vid] = buf.getvalue()
        while len(_vcache) > 50:
            _vcache.popitem(last=False)
    return Response(_vcache[vid], media_type="audio/ogg", headers={"Cache-Control": "private, max-age=86400"})

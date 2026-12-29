"""Inkassa bot (webhook rejimi, barsik-bot serveri ichida).

Ro'yxatdan o'tish: /start -> ism -> telefon (tugma) -> egasiga ✅/❌ so'rov.
Ish oqimi: /start -> sana tugmalari -> "йук / кушилади" xabari -> "N ta filial bor" ->
kechagi bilan solishtirib tasdiq so'raydi -> ✅ -> инкасса DD,MM.xlsx (nusxasi egasiga).
Reportlar: Safia Finance'dan Telegram Business orqali yoki egasi forward qilsa.
"""
from __future__ import annotations

import asyncio
import html
from . import logic as logic_mod
import io
import logging
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (BufferedInputFile, BusinessConnection, CallbackQuery, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup,
                           ReplyKeyboardRemove)

from . import store
from .logic import Reja, Sorov, Xato, parse_xabar, tayyorla, vnesenie_matni, yakunla

log = logging.getLogger("inkassa")

TOKEN = os.getenv("INKASSA_BOT_TOKEN", "").strip()
SAFIA_BOT = os.getenv("INKASSA_SAFIA_BOT", "").strip().lstrip("@").lower()
SANALAR_SONI = int(os.getenv("INKASSA_SANALAR", "5") or 5)
REPORT_RE = re.compile(r"^report_(\d{2}\.\d{2}\.\d{4})\.xlsx$", re.I)
ALLOWED_UPDATES = ["message", "callback_query", "business_connection", "business_message"]

bot: Bot | None = None
dp = Dispatcher()
sessiya: dict[int, dict] = {}        # uid -> {"sana": date, "reja": Reja|None, "kutish": bool}


def _saqla(uid: int) -> None:
    """Sessiyani bazaga yozadi (server qayta ishga tushsa tiklanadi)."""
    s = sessiya.get(uid)
    if not s:
        return
    r = s.get("reja")
    kech = r.kech_javob if r is not None else s.get("kech_saqlangan")
    try:
        store.sessiya_saqla(uid, s["sana"], s.get("matn", []), kech, s.get("yomon") or ())
    except Exception:
        log.exception("sessiya saqlanmadi")


def _tugat(uid: int) -> None:
    sessiya.pop(uid, None)
    try:
        store.sessiya_ochir(uid)
    except Exception:
        log.exception("sessiya o'chirilmadi")


def _tikla(uid: int) -> dict | None:
    """Xotirada yo'q bo'lsa (deploy/uxlash) — bazadan tiklaydi."""
    try:
        t = store.sessiya_ol(uid)
    except Exception:
        log.exception("sessiya o'qilmadi")
        return None
    if not t:
        return None
    sana, matn, kech, yomon = t
    s = {"sana": sana, "reja": None, "kutish": True, "matn": matn, "task": None, "msg": None,
         "kech_saqlangan": kech, "yomon": yomon}
    sessiya[uid] = s
    return s
royxat_bosqich: dict[int, str] = {}  # uid -> "ism" | "tel"


# ------------------------------------------------------------------ yordamchilar
def owner_id() -> int:
    v = os.getenv("INKASSA_OWNER_ID", "").strip() or store.get_meta("owner_id")
    return int(v) if v.lstrip("-").isdigit() else 0


def ruxsat(uid: int) -> bool:
    if uid == owner_id():
        return True
    u = store.get_user(uid)
    return bool(u and u.holat == "ruxsat")


async def to_owner(text: str, **kw) -> None:
    if owner_id():
        await bot.send_message(owner_id(), text, **kw)


def fmt(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def royxat(sarlavha: str, items: list[str]) -> str:
    return f"{sarlavha} ({len(items)}):\n" + "\n".join(f"  • {i}" for i in items) if items else ""


OLISH = "💰 Inkassatsiya olish"
TUZAT = "✏️ Faylni tuzatish"
tuzat: dict[int, dict] = {}   # uid -> {"fayl": (nom, bytes) | None, "matn": [str], "task": Task | None}


def asosiy_klaviatura() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=OLISH)], [KeyboardButton(text=TUZAT)]],
                               resize_keyboard=True, is_persistent=True)


async def sanalarni_korsat(chat_id: int) -> None:
    sanalar = store.report_dates(SANALAR_SONI)
    if not sanalar:
        await bot.send_message(chat_id, "Hozircha birorta report yo'q. Safia Finance'dan kelishini kuting.")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"📅 {d:%d.%m.%Y}", callback_data=f"sana:{d:%Y-%m-%d}")] for d in sanalar])
    await bot.send_message(chat_id, "Qaysi kunning inkassatsiyasi kerak?", reply_markup=kb)


# ------------------------------------------------------------------ ro'yxatdan o'tish
@dp.message(CommandStart())
async def start(m: Message) -> None:
    if m.chat.type != "private":
        return
    uid = m.from_user.id
    if not owner_id():
        store.set_meta("owner_id", str(uid))
        await m.answer("Siz botning egasi sifatida belgilandingiz ✅\n"
                       "Yangi foydalanuvchi ro'yxatdan o'tganda sizga so'rov keladi.")
    if ruxsat(uid):
        royxat_bosqich.pop(uid, None)
        _tugat(uid)
        await m.answer("Inkassatsiya olish uchun pastdagi tugmani bosing 👇", reply_markup=asosiy_klaviatura())
        await sanalarni_korsat(m.chat.id)
        return
    u = store.get_user(uid)
    if u and u.holat == "kutmoqda":
        await m.answer("So'rovingiz yuborilgan. Ruxsat berilishi bilan sizga xabar keladi.")
        return
    if u and u.holat == "rad":
        await m.answer("Kechirasiz, sizga ruxsat berilmagan.")
        return
    royxat_bosqich[uid] = "ism"
    await m.answer("Assalomu alaykum! 👋\nBoshlash uchun ro'yxatdan o'ting.\n<b>Ism va familiyangizni yozing:</b>",
                   parse_mode="HTML", reply_markup=ReplyKeyboardRemove())


async def royxat_ism(m: Message) -> None:
    uid = m.from_user.id
    store.upsert_user(uid, ism=m.text.strip()[:120], holat="toldirmoqda", username=m.from_user.username or "")
    royxat_bosqich[uid] = "tel"
    kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📱 Telefon raqamni yuborish", request_contact=True)]],
                             resize_keyboard=True, one_time_keyboard=True)
    await m.answer("Rahmat! Endi <b>telefon raqamingizni</b> yuboring — pastdagi tugmani bosing.",
                   parse_mode="HTML", reply_markup=kb)


@dp.message(F.contact)
async def royxat_tel(m: Message) -> None:
    uid = m.from_user.id
    if royxat_bosqich.get(uid) != "tel":
        return
    if m.contact.user_id != uid:
        await m.answer("Iltimos, o'zingizning raqamingizni tugma orqali yuboring.")
        return
    u = store.upsert_user(uid, tel=m.contact.phone_number, holat="kutmoqda")
    royxat_bosqich.pop(uid, None)
    await m.answer("Rahmat! So'rovingiz yuborildi. Ruxsat berilishi bilan sizga xabar keladi.",
                   reply_markup=ReplyKeyboardRemove())
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Ruxsat berish", callback_data=f"rux:{uid}"),
        InlineKeyboardButton(text="❌ Rad etish", callback_data=f"rad:{uid}")]])
    await to_owner(f"🙋 Yangi so'rov\nIsm: {u.ism}\nTelefon: +{u.tel.lstrip('+')}\n"
                   f"Telegram: {'@' + u.username if u.username else m.from_user.full_name}\nid: {uid}",
                   reply_markup=kb)


@dp.callback_query(F.data.startswith(("rux:", "rad:")))
async def ruxsat_qaror(c: CallbackQuery) -> None:
    if c.from_user.id != owner_id():
        return await c.answer()
    uid = int(c.data[4:])
    ok = c.data.startswith("rux:")
    store.upsert_user(uid, holat="ruxsat" if ok else "rad")
    await c.message.edit_text((c.message.text or "") + ("\n\n✅ Ruxsat berildi" if ok else "\n\n❌ Rad etildi"))
    await bot.send_message(uid, "✅ Sizga ruxsat berildi! /start bosing." if ok
                           else "Kechirasiz, so'rovingiz rad etildi.")
    await c.answer()


# ------------------------------------------------------------------ inkassatsiya
@dp.callback_query(F.data.startswith("sana:"))
async def sana_tanlandi(c: CallbackQuery) -> None:
    if not ruxsat(c.from_user.id):
        return await c.answer()
    d = datetime.strptime(c.data[5:], "%Y-%m-%d").date()
    sessiya[c.from_user.id] = {"sana": d, "reja": None, "kutish": True, "matn": [], "task": None, "msg": None}
    _saqla(c.from_user.id)
    await c.message.edit_text(f"📅 {d:%d.%m.%Y} tanlandi.")
    await c.message.answer(
        "Menga yuboring: qaysi filiallar <b>йук</b> va qaysilari <b>кушилади</b>.\n"
        "Hech narsa bo'lmasa — «йук» deb yozing.", parse_mode="HTML")
    await c.answer()


def filial_matni(r: Reja) -> str:
    """1-xabar: reportda nechta filial bor; kechagida bo'lib bugun yo'qlari — so'raymiz."""
    if r.faqat:
        t = (f"📋 {r.sana:%d.%m.%Y} — <b>faqat ro'yxat kuni</b>: faylga faqat ro'yxatdagi filiallar tushadi. "
             f"Reportda ulardan {r.filiallar} ta bor")
        if r.kech_javob and r.kech_tanlangan:
            t += f" + {len(r.kech_tanlangan)} ta 0 bilan = {r.filiallar + len(r.kech_tanlangan)} ta"
        t += "."
        if r.kechagidan:
            roy = "\n".join(f"  • {x}" for x in r.kechagidan)
            if r.kech_javob is None:
                t += (f"\n\n❓ Ro'yxatdagi filiallardan shular reportda yo'q ({len(r.kechagidan)} ta):\n{roy}\n"
                      "<b>0 bilan qo'shilsinmi?</b>")
            elif r.kech_javob:
                t += f"\n\n➕ 0 bilan qo'shildi ({len(r.kechagidan)} ta):\n{roy}"
            else:
                t += f"\n\n▫️ Qo'shilmadi ({len(r.kechagidan)} ta):\n{roy}"
        return t
    t = f"📊 {r.sana:%d.%m.%Y} reportida {r.filiallar} ta filial bor"
    # «siz N ta dedingiz — yetmayapti» faqat kechagilar bo'yicha savol turganda (qaror uchun yordam).
    # Javob berilgach yoki savol bo'lmasa chiqmaydi — yakuniy tekshiruv «Итог» qatorida.
    if r.spisok and r.kechagidan and r.kech_javob is None:
        t += f", siz {r.spisok} ta dedingiz" + (" ✅" if r.filiallar == r.spisok else
                                                 f" — <b>{r.spisok - r.filiallar} ta yetmayapti</b>" if r.filiallar < r.spisok
                                                 else f" — {r.filiallar - r.spisok} ta ko'p")
    elif r.kech_javob and r.kech_tanlangan:
        t += f" + {len(r.kech_tanlangan)} ta kechagidan = {r.filiallar + len(r.kech_tanlangan)} ta"
    t += "."
    if r.kechagidan:
        roy = "\n".join(f"  • {x}" for x in r.kechagidan)
        if r.kech_javob is None:
            t += (f"\n\n❓ Kechagi ({r.kechagi:%d.%m}) filiallardan shular bugun yo'q ({len(r.kechagidan)} ta):\n{roy}\n"
                  "<b>0 bilan qo'shilsinmi?</b>")
        elif r.kech_javob:
            t += f"\n\n➕ Kechagidan 0 bilan qo'shildi ({len(r.kechagidan)} ta):\n{roy}"
        else:
            t += f"\n\n▫️ Kechagidan qo'shilmadi ({len(r.kechagidan)} ta):\n{roy}"
    return t


def tasdiq_matni(r: Reja, sorov: Sorov | None = None, tasdiqlandi: bool = False) -> str:
    """2-xabar: inkassator yuborgani bo'yicha nima o'chirildi / qo'shildi, natija, tasdiq."""
    fil, huj, summa = r.natija_soni(kechagini_qosh=True)
    ogoh = list(r.ogohlantirish)
    savol = ""
    if sorov and sorov.itogo and huj != sorov.itogo:
        farq = huj - sorov.itogo
        if farq > 0:
            savol = (f"❗ Итого {sorov.itogo} ta bo'lishi kerak edi, lekin <b>{farq} ta ko'p</b> chiqdi.\n"
                     f"<b>Qaysi filial ortiqcha?</b> Yozing: «Filial йук»")
        else:
            savol = (f"❗ Итого {sorov.itogo} ta bo'lishi kerak edi, lekin <b>{-farq} ta kam</b> chiqdi.\n"
                     f"<b>Qaysi filial qo'shiladi?</b> Yozing: «DD.MM.YY Filial кушилади»"
                     + (" yoki pastdagi tugma bilan 0 bilan qo'shing." if r.kechagidan and not r.kech_javob else ""))
    parts = [
        "Siz yuborganingiz bo'yicha:\n" + filial_matni(r),
        royxat("➖ O'chirildi", r.ochiriladi),
        royxat("📥 Qo'shildi", [f"{q[0][:5]} {q[1]} — {fmt(q[4])}" for q in r.qoshiladi]),
        royxat("💵 Внесение (minus qilindi)", [vnesenie_matni(v) for v in r.vnesenie]),
        f"Umumiy: {fil} ta filial + {len(r.qoshiladi)} ta qo'shilgan = <b>{huj} ta hujjat</b>\n"
        f"Jami: <b>{fmt(summa)} so'm</b>",
    ]
    if r.taxmin:
        parts.append("ℹ️ Shunday tushundim:\n" + "\n".join(f"  • {x}" for x in r.taxmin))
    if ogoh:
        parts.append("⚠️ " + "\n⚠️ ".join(ogoh))
    if tasdiqlandi:   # tasdiqdan keyin savollar o'rniga yakuniy holat
        if sorov and sorov.itogo and huj != sorov.itogo:
            parts.append(f"⚠️ Итого {sorov.itogo} ta edi, {huj} ta bilan tasdiqlandi.")
        elif sorov and sorov.itogo:
            parts.append(f"✅ Итог to'g'ri: {huj} ta.")
        parts.append("✅ <b>Tasdiqlandi</b>")
        return "\n\n".join(p for p in parts if p)
    if r.oqilmadi:
        parts.append(f"❗ <b>O'qilmadi ({len(r.oqilmadi)})</b> — to'g'rilab qayta yuboring:\n"
                     + "\n".join(f"  • <code>{html.escape(q)}</code> — {html.escape(sb)}" for q, sb in r.oqilmadi)
                     + "\n\nMasalan: «Сингапурский йук» yoki «18.12.26 Центрбанк кушилади»")
        return "\n\n".join(p for p in parts if p)
    if savol:
        parts.append(savol)
    else:
        if sorov and sorov.itogo:
            parts.append(f"✅ Итог to'g'ri: {huj} ta.")
        parts.append("<b>Tasdiqlaysizmi?</b>")
    return "\n\n".join(p for p in parts if p)


def tasdiq_tugmalari(r: Reja, sorov: Sorov | None = None) -> InlineKeyboardMarkup:
    _, huj, _ = r.natija_soni(kechagini_qosh=True)
    if r.kechagidan and r.kech_javob is None:   # avval kechagilar bo'yicha javob
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=f"➕ Qo'shamiz ({len(r.kechagidan)} ta)", callback_data="kq:1"),
            InlineKeyboardButton(text="➖ Qo'shmaymiz", callback_data="kq:0")]])
    qator = []
    if r.kechagidan:   # fikr o'zgarsa
        qator.append([InlineKeyboardButton(
            text=("↩️ Olib tashlash" if r.faqat else "↩️ Kechagilarni olib tashlash") if r.kech_javob
            else (f"↩️ 0 bilan qo'shish ({len(r.kechagidan)} ta)" if r.faqat
                  else f"↩️ Kechagilarni qo'shish ({len(r.kechagidan)} ta)"),
            callback_data="kq:0" if r.kech_javob else "kq:1")])
    if r.oqilmadi or (sorov and sorov.itogo and huj != sorov.itogo):   # avval javob kutamiz; baribir tasdiqlash ham mumkin
        qator.append([InlineKeyboardButton(text=f"✅ Baribir tasdiqlayman ({huj} ta)", callback_data="ok:1")])
    else:
        qator.append([InlineKeyboardButton(text="✅ Tasdiqlayman", callback_data="ok:1"),
                      InlineKeyboardButton(text="✏️ O'zgartiramiz", callback_data="qayta")])
    return InlineKeyboardMarkup(inline_keyboard=qator)


@dp.message(F.text & ~F.text.startswith("/"))
async def xabar(m: Message) -> None:
    if m.chat.type != "private":
        return
    uid = m.from_user.id
    if royxat_bosqich.get(uid) == "ism":
        return await royxat_ism(m)
    if royxat_bosqich.get(uid) == "tel":
        await m.answer("Telefon raqamni pastdagi tugma orqali yuboring 👇")
        return
    if not ruxsat(uid):
        await m.answer("Botdan foydalanish uchun /start bosib ro'yxatdan o'ting.")
        return
    if m.text.strip() == TUZAT:
        eski = tuzat.pop(uid, None)
        if eski and eski.get("task"):
            eski["task"].cancel()
        tuzat[uid] = {"fayl": None, "matn": [], "task": None}
        await m.answer("📎 Tuzatiladigan <b>инкасса</b> faylini yuboring (.xlsx).", parse_mode="HTML")
        return
    if m.text.strip() == OLISH:
        tuzat.pop(uid, None)
        old_s = sessiya.get(uid)
        _tugat(uid)
        if old_s and old_s.get("task"):
            old_s["task"].cancel()
        await sanalarni_korsat(m.chat.id)
        return
    if uid in tuzat:
        t = tuzat[uid]
        if not t["fayl"]:
            await m.answer("Avval tuzatiladigan инкасса faylini yuboring 📎")
            return
        t["matn"].append(m.text)
        if t.get("task"):
            t["task"].cancel()
        t["task"] = asyncio.create_task(_tuzat_tahlil(uid, m.chat.id))
        return
    s = sessiya.get(uid) or _tikla(uid)
    if not s:
        await sanalarni_korsat(m.chat.id)
        return
    # Inkassator odatda bir nechta xabar yozadi (yoki forward qilinadi) — hammasini yig'ib, 3 soniya jim
    # turgach birga o'qiymiz. Tasdiqdan oldin yana xabar kelsa, u ham qo'shiladi va hisob yangilanadi.
    yomon = s.get("yomon") or set()
    if yomon:  # oldin o'qilmagan qatorlar o'rniga to'g'rilangani keladi — eskisini olib tashlaymiz
        s["matn"] = ["\n".join(q for q in t.splitlines() if q.strip() not in yomon) for t in s["matn"]]
        s["yomon"] = set()
    s["matn"].append(m.text)
    _saqla(uid)
    if s.get("task"):
        s["task"].cancel()
    s["task"] = asyncio.create_task(_tahlil(uid, m.chat.id))


async def _tuzat_tahlil(uid: int, chat_id: int, kut: float = 3.0) -> None:
    """Yuborilgan инкасса faylidan «йук»larni o'chirib, «кушилади»larni qo'shib, qaytaradi."""
    from .logic import faylni_tuzat
    try:
        await asyncio.sleep(kut)
    except asyncio.CancelledError:
        return
    t = tuzat.get(uid)
    if not t or not t["fayl"]:
        return
    t["task"] = None
    sorov = Sorov()
    for x in t["matn"]:
        parse_xabar(x, sorov)
    if not sorov.yoq and not sorov.qoshish:
        await bot.send_message(chat_id, "Tushunmadim. Masalan: «Кибрай йук» yoki «20.12 Чирчик кушилади».")
        t["matn"] = []
        return
    nom, data = t["fayl"]
    ish = Path(tempfile.mkdtemp(prefix="inkassa_tuz_"))
    papka = None
    try:
        kirish = ish / "in" / nom
        kirish.parent.mkdir(parents=True)
        kirish.write_bytes(data)
        sanalar = [q[0] for q in sorov.qoshish if q[0]] + store.report_dates(1)
        papka = store.dump_reports(max(sanalar), days=40) if sanalar else ish / "rep"
        papka.mkdir(parents=True, exist_ok=True)
        store.yopiq_yukla()
        r = faylni_tuzat(kirish, sorov, papka, ish / "out")
        yangi = r.fayl.read_bytes()
    except Xato as e:
        await bot.send_message(chat_id, f"❗ {e}")
        return
    except Exception as e:
        log.exception("fayl tuzatish")
        await bot.send_message(chat_id, f"❗ Faylni o'qib bo'lmadi: {e}")
        return
    finally:
        shutil.rmtree(ish, ignore_errors=True)
        if papka:
            shutil.rmtree(papka, ignore_errors=True)
    qism = [royxat("➖ O'chirildi", r.ochirildi),
            royxat("📥 Qo'shildi", [f"{q[0][:5]} {q[1]} — {fmt(q[4])}" for q in r.qoshildi])]
    if r.oqilmadi:
        qism.append(f"❗ <b>O'qilmadi ({len(r.oqilmadi)})</b> — to'g'rilab qayta yuboring:\n"
                    + "\n".join(f"  • <code>{html.escape(q)}</code> — {html.escape(sb)}" for q, sb in r.oqilmadi))
    qism.append(f"Jami: <b>{r.hujjatlar} ta hujjat</b>, <b>{fmt(r.summa)} so'm</b>")
    await bot.send_message(chat_id, "\n\n".join(x for x in qism if x), parse_mode="HTML")
    await bot.send_document(chat_id, BufferedInputFile(yangi, filename=nom), caption="✏️ Tuzatilgan fayl")
    # keyingi o'zgarishlar shu yangi faylga qo'llanadi
    t.update(fayl=(nom, yangi), matn=[])


async def _tahlil(uid: int, chat_id: int, kut: float = 3.0) -> None:
    try:
        await asyncio.sleep(kut)
    except asyncio.CancelledError:
        return
    s = sessiya.get(uid)
    if not s:
        return
    s["task"] = None
    sorov = Sorov()
    for t in s["matn"]:
        parse_xabar(t, sorov)
    yozilgan_sana, sorov.sana = sorov.sana, s["sana"]
    hech_narsa = any(re.fullmatch(r"\s*(йук|йўқ|yo'?q|нет)\s*", t.lower()) for t in s["matn"])
    if not sorov.yoq and not sorov.qoshish and not sorov.oqilmadi and not hech_narsa \
            and not (sorov.boshqa and s["sana"] in logic_mod.FAQAT_ROYXAT):
        await bot.send_message(chat_id, "Tushunmadim 🤔 Har bir qatorda «... йук» yoki «DD.MM.YY ... кушилади» bo'lsin.")
        s["matn"] = []
        return
    papka = store.dump_reports(s["sana"])
    try:
        store.yopiq_yukla()
        reja = tayyorla(sorov, papka)
    except Xato as e:
        await bot.send_message(chat_id, f"⏳ {e}")
        return
    finally:
        shutil.rmtree(papka, ignore_errors=True)
    if yozilgan_sana and yozilgan_sana != s["sana"]:
        reja.ogohlantirish.insert(0, f"Xabarda sana {yozilgan_sana:%d.%m.%Y}, lekin {s['sana']:%d.%m.%Y} tanlangan.")
    if s.get("msg"):  # eski tasdiq tugmalarini o'chiramiz
        try:
            await bot.edit_message_reply_markup(chat_id=chat_id, message_id=s["msg"], reply_markup=None)
        except Exception:
            pass
    eski = s.get("reja")
    if eski is not None and eski.sana == reja.sana:   # oldin tanlangan takliflar saqlanadi
        if eski.kech_javob is not None and set(eski.kechagidan) == set(reja.kechagidan):
            reja.kech_javob = eski.kech_javob
            reja.kech_tanlangan = list(reja.kechagidan) if reja.kech_javob else []
    elif eski is None and s.get("kech_saqlangan") is not None and reja.kechagidan:   # bazadan tiklangan
        reja.kech_javob = s["kech_saqlangan"]
        reja.kech_tanlangan = list(reja.kechagidan) if reja.kech_javob else []
    s["reja"], s["sorov"] = reja, sorov
    s["yomon"] = {q for q, _ in reja.oqilmadi}
    _saqla(uid)
    await _korsat(s, chat_id)


async def _korsat(s: dict, chat_id: int) -> None:
    """Ko'rib chiqish fayli + tasdiq xabari (eskilarini o'chirib, yangisini yuboradi)."""
    reja, sorov = s["reja"], s.get("sorov")
    out = Path(tempfile.mkdtemp(prefix="inkassa_out_"))
    try:
        n = yakunla(reja, out, kechagini_qosh=True)
        s["fayl"] = (n.fayl.name, n.fayl.read_bytes())
        s["natija"] = n
    finally:
        shutil.rmtree(out, ignore_errors=True)
    for k in ("doc_msg", "msg"):
        if s.get(k):
            try:
                await bot.delete_message(chat_id, s[k])
            except Exception:
                pass
            s[k] = None
    dm = await bot.send_document(chat_id, BufferedInputFile(s["fayl"][1], filename=s["fayl"][0]),
                                 caption="📎 Faylni ochib ko'rib chiqing 👇")
    s["doc_msg"] = getattr(dm, "message_id", None)
    msg = await bot.send_message(chat_id, tasdiq_matni(reja, sorov), reply_markup=tasdiq_tugmalari(reja, sorov),
                                 parse_mode="HTML")
    s["msg"] = msg.message_id


async def _tiklab_hisobla(c: CallbackQuery, kech: bool | None = None) -> bool:
    """Server qayta ishga tushgan bo'lsa: sessiyani bazadan tiklab, qayta hisoblab yuboradi."""
    s = _tikla(c.from_user.id)
    if not s or not s["matn"]:
        await c.answer("Sessiya eskirgan, sanani qayta tanlang.", show_alert=True)
        return False
    if kech is not None:
        s["kech_saqlangan"] = kech
    try:
        await c.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await c.answer("Server yangilangan edi — qayta hisobladim, tekshirib tasdiqlang.", show_alert=True)
    await _tahlil(c.from_user.id, c.message.chat.id, kut=0)
    return True


@dp.callback_query(F.data.startswith("kq:"))
async def kech_tanla(c: CallbackQuery) -> None:
    s = sessiya.get(c.from_user.id)
    if not s or not s.get("reja"):
        await _tiklab_hisobla(c, kech=c.data == "kq:1")
        return
    r = s["reja"]
    r.kech_javob = c.data == "kq:1"
    r.kech_tanlangan = list(r.kechagidan) if r.kech_javob else []
    _saqla(c.from_user.id)
    await c.answer("Qo'shildi ✅" if r.kech_javob else "Qo'shilmadi")
    await _korsat(s, c.message.chat.id)


@dp.callback_query(F.data == "qayta")
async def qayta(c: CallbackQuery) -> None:
    s = sessiya.get(c.from_user.id) or _tikla(c.from_user.id)
    if s:
        s["reja"], s["msg"], s["fayl"] = None, None, None   # oldingi yozganlari (matn) saqlanadi
    await c.message.edit_reply_markup(reply_markup=None)
    await c.message.answer(
        "Nimani o'zgartiramiz? Faqat o'zgarishni yozing:\n"
        "• olib tashlash kerak bo'lsa — «Филиал йук»\n"
        "• qo'shish kerak bo'lsa — «DD.MM.YY Филиал кушилади»\n"
        "Oldin yozganlaringiz saqlanadi, men qayta hisoblayman.")
    await c.answer()


@dp.callback_query(F.data.startswith("ok:"))
async def tasdiq(c: CallbackQuery) -> None:
    s = sessiya.get(c.from_user.id)
    if not s or not s.get("fayl"):
        await _tiklab_hisobla(c)
        return
    if s.get("reja") is not None and s["reja"].kechagidan and s["reja"].kech_javob is None:
        await c.answer("Avval kechagi filiallar bo'yicha javob bering.", show_alert=True)
        return
    try:   # «Tasdiqlaysizmi?» o'rniga «✅ Tasdiqlandi»
        await c.message.edit_text(tasdiq_matni(s["reja"], s.get("sorov"), tasdiqlandi=True),
                                  parse_mode="HTML", reply_markup=None)
    except Exception:
        await c.message.edit_reply_markup(reply_markup=None)
    n, (nom, data) = s["natija"], s["fayl"]
    try:  # statistika uchun saqlaymiz (xato bo'lsa ham tasdiq to'xtamaydi)
        n.fayl = _BytesFayl(nom, data)
        store.save_kun(s["reja"], n, c.from_user.full_name)
    except Exception:
        log.exception("Statistikaga saqlab bo'lmadi")
    if s.get("doc_msg"):
        try:
            await bot.delete_message(c.message.chat.id, s["doc_msg"])
        except Exception:
            pass
    await bot.send_document(c.message.chat.id, BufferedInputFile(data, filename=nom),
                            caption=f"✅ Tasdiqlangan fayl\n{nom} — {n.hujjatlar} ta hujjat. Rahmat!",
                            reply_markup=asosiy_klaviatura())
    if owner_id() and c.from_user.id != owner_id():
        izoh = "\n".join(n.izoh + [f"⚠️ {o}" for o in n.ogohlantirish])
        await bot.send_document(
            owner_id(), BufferedInputFile(data, filename=nom),
            caption=(f"✅ {c.from_user.full_name} tasdiqladi.\n{nom}\nFiliallar: {n.filiallar} | "
                     f"Hujjatlar: {n.hujjatlar}\nJami: {fmt(n.summa)} so'm\n\n{izoh}")[:1024])
    _tugat(c.from_user.id)
    await c.answer("Tayyor ✅")


# ------------------------------------------------------------------ reportlarni qabul qilish
async def save_report(m: Message) -> bool:
    doc = m.document
    mt = REPORT_RE.match(doc.file_name or "") if doc else None
    if not mt:
        return False
    sana = datetime.strptime(mt.group(1), "%d.%m.%Y").date()
    buf = io.BytesIO()
    await bot.download(doc, destination=buf)
    store.save_report(sana, buf.getvalue())
    log.info("Report saqlandi: %s", sana)
    await to_owner(f"📥 report_{sana:%d.%m.%Y}.xlsx saqlandi.")
    return True


@dp.business_connection()
async def on_connection(bc: BusinessConnection) -> None:
    if not owner_id():
        store.set_meta("owner_id", str(bc.user.id))
    await to_owner("🔗 Business ulanish " + ("yoqildi." if bc.is_enabled else "o'chirildi."))


@dp.business_message()
async def on_business(m: Message) -> None:
    u = m.from_user
    if u and u.is_bot and (not SAFIA_BOT or (u.username or "").lower() == SAFIA_BOT):
        await save_report(m)


@dp.message(F.document)
async def doc(m: Message) -> None:
    u = m.from_user
    # Guruh: Safia Finance boti guruhga report tashlasa, o'zi saqlaymiz (Bot-to-Bot mode, admin, privacy off)
    if m.chat.type in ("group", "supergroup"):
        if u and ((u.is_bot and (not SAFIA_BOT or (u.username or "").lower() == SAFIA_BOT))
                  or u.id == owner_id()):
            await save_report(m)
        return
    if u and u.id in tuzat and ruxsat(u.id):
        nom = m.document.file_name or "инкасса.xlsx"
        if not nom.lower().endswith(".xlsx"):
            await m.answer("Faqat .xlsx fayl yuboring.")
            return
        buf = io.BytesIO()
        await bot.download(m.document, destination=buf)
        tuzat[u.id].update(fayl=(nom, buf.getvalue()), matn=[])
        await m.answer(f"✅ {nom} qabul qilindi.\n\nEndi yozing (bir yoki bir nechta xabarda):\n"
                       "• olib tashlash — «Филиал йук»\n"
                       "• qo'shish — «DD.MM Филиал кушилади» (summa yozilmasa — o'sha kun reportidan)")
        return
    if u and u.id == owner_id() and not await save_report(m):
        await m.answer("Bu report_DD.MM.YYYY.xlsx fayli emas.")


# ------------------------------------------------------------------ egasi buyruqlari
@dp.message(Command("holat"))
async def holat(m: Message) -> None:
    if m.from_user.id != owner_id():
        return
    sanalar = ", ".join(f"{d:%d.%m}" for d in store.report_dates(SANALAR_SONI)) or "yo'q"
    belgi = {"ruxsat": "✅", "kutmoqda": "⏳", "rad": "❌"}
    odam = [f"{belgi[u.holat]} {u.ism} {('+' + u.tel.lstrip('+')) if u.tel else ''} — id {u.tg_id}"
            for u in store.users()]
    await m.answer(f"Reportlar: {sanalar}\n\nFoydalanuvchilar:\n" + ("\n".join(odam) or "yo'q") +
                   "\n\nRuxsatni bekor qilish: /olib <id>\nRuxsat berish: /ruxsat <id>"
                   "\nVaqtincha yopiq filiallar: /yopiq")


@dp.message(Command("ruxsat", "olib"))
async def ruxsat_buyruq(m: Message) -> None:
    if m.from_user.id != owner_id():
        return
    ber = m.text.startswith("/ruxsat")
    ids = [int(x) for x in re.findall(r"\d+", m.text or "")]
    for i in ids:
        store.upsert_user(i, holat="ruxsat" if ber else "rad")
        _tugat(i)
        if ber:
            await bot.send_message(i, "✅ Sizga ruxsat berildi! /start bosing.")
    await m.answer(("Ruxsat berildi: " if ber else "Ruxsat bekor qilindi: ") + (", ".join(map(str, ids)) or "—"))


@dp.message(Command("royxat"))
async def royxat_buyruq(m: Message) -> None:
    """/royxat — ro'yxat kunlari; /royxat 28.12.2026 — qo'shish; /royxat 28.12.2026 yoq — olib tashlash."""
    if m.from_user.id != owner_id():
        return
    from . import logic
    kunlar = store.faqat_yukla()
    matn = re.sub(r"^/\w+(@\w+)?", "", m.text or "").strip()
    for sm in re.finditer(logic.SANA_RE, matn):
        d = logic._sana(sm.group(1))
        if re.search(r"\b(yoq|yo'q|нет|olib)", matn.lower()):
            kunlar.discard(d)
        else:
            kunlar.add(d)
    if matn:
        store.faqat_saqla(kunlar)
    await m.answer("📋 «Faqat ro'yxat» kunlari:\n"
                   + ("\n".join(f"• {d:%d.%m.%Y}" for d in sorted(kunlar)) or "yo'q")
                   + f"\n\nShu kunlarda faylga tushadigan filiallar ({len(logic.FAQAT_FILIALLAR)} ta):\n"
                   + "\n".join(f"• {v}" for v in logic.FAQAT_FILIALLAR.values())
                   + "\n\nQo'shish: /royxat 28.12.2026\nOlib tashlash: /royxat 28.12.2026 yoq")


@dp.message(Command("vnesenie"))
async def vnesenie_buyruq(m: Message) -> None:
    """/vnesenie — ro'yxat; /vnesenie 27.12.2026 yoq — shu kun ayirilmaydi; /vnesenie 27.12.2026 ha — yana ayiriladi."""
    if m.from_user.id != owner_id():
        return
    from . import logic
    kunlar = store.vn_yukla()
    matn = re.sub(r"^/\w+(@\w+)?", "", m.text or "").strip()
    sm = re.search(logic.SANA_RE, matn)
    if sm:
        d = logic._sana(sm.group(1))
        if re.search(r"\b(ha|да|yoq_emas|qayt)", matn[sm.end():].lower()):
            kunlar.discard(d)
        else:
            kunlar.add(d)
        store.vn_saqla(kunlar)
    await m.answer("💵 Vnesenie ayirilmaydigan kunlar:\n"
                   + ("\n".join(f"• {d:%d.%m.%Y}" for d in sorted(kunlar)) or "yo'q")
                   + "\n\nQo'shish: /vnesenie 27.12.2026\nQaytarish: /vnesenie 27.12.2026 ha")


@dp.message(Command("yopiq", "ochiq"))
async def yopiq_buyruq(m: Message) -> None:
    """/yopiq — ro'yxat; /yopiq Инха, Гёте 17.01.2027 — qo'shish; /ochiq Инха — olib tashlash."""
    if m.from_user.id != owner_id():
        return
    from datetime import date as _date
    from . import logic
    royxat = store.yopiq_yukla()
    matn = re.sub(r"^/\w+(@\w+)?", "", m.text or "").strip()
    ochish = (m.text or "").startswith("/ochiq")
    if matn:
        sm = re.search(logic.SANA_RE + r"\s*$", matn)
        ochiladi = logic._sana(sm.group(1)) if sm else None
        nomlar = [x.strip() for x in re.split(r"[,\n;]+", matn[: sm.start()] if sm else matn) if x.strip()]
        if not ochish and not ochiladi:
            await m.answer("Sanani ham yozing: /yopiq Инха, Гёте 17.01.2027 (shu sanadan yana ochiladi)")
            return
        dates = store.report_dates(1)
        papka = store.dump_reports(dates[0]) if dates else None
        try:
            hamma = sorted({r[1] for f in (papka.glob("report_*.xlsx") if papka else []) for r in logic.load_report(f)})
        finally:
            if papka:
                shutil.rmtree(papka, ignore_errors=True)
        topilmadi = []
        for n in nomlar:
            top = logic.find_branch(n, hamma)
            kod = logic.code(top[0]) if len(top) == 1 else (n.upper() if re.fullmatch(r"[Ww]\d+", n) else None)
            if not kod:
                topilmadi.append(n)
            elif ochish:
                royxat.pop(kod, None)
            else:
                royxat[kod] = ochiladi
        store.yopiq_saqla(royxat)
        if topilmadi:
            await m.answer("Topilmadi: " + ", ".join(topilmadi))
    bugun = _date.today()
    qator = [f"• {k} — {d:%d.%m.%Y} dan ochiladi" + ("" if bugun < d else " (muddati o'tdi)")
             for k, d in sorted(royxat.items(), key=lambda x: x[1])]
    await m.answer("🔒 Vaqtincha yopiq filiallar:\n" + ("\n".join(qator) or "yo'q") +
                   "\n\nQo'shish: /yopiq Инха, Гёте 17.01.2027\nOlib tashlash: /ochiq Инха")


class _BytesFayl:
    """save_kun fayl nomi va baytlarini Path kabi o'qiydi."""
    def __init__(self, name: str, data: bytes):
        self.name, self._d = name, data

    def read_bytes(self) -> bytes:
        return self._d


async def menyu_tugmasi(base_url: str) -> None:
    from aiogram.types import MenuButtonWebApp, WebAppInfo
    await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
        text="📊 Статистика", web_app=WebAppInfo(url=f"{base_url}/inkassa/app/")))


# ------------------------------------------------------------------ server bilan ulash
def make() -> Bot | None:
    global bot
    if TOKEN and bot is None:
        bot = Bot(TOKEN)
    return bot

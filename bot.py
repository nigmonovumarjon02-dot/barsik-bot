import re

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (BotCommand, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
                           MenuButtonCommands, MenuButtonWebApp, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove,
                           WebAppInfo)

import config
from db import Session, User, engine, get_or_create, pending


def esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def open_kb(text: str = "📝 Testni boshlash") -> InlineKeyboardMarkup | None:
    url = config.webapp_url()
    if not url:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text, web_app=WebAppInfo(url=url))]])


PHONE_KB = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📱 Raqamni yuborish", request_contact=True)]],
                               resize_keyboard=True, one_time_keyboard=True)
PHONE_RE = re.compile(r"^\+?\d[\d\s\-()]{8,16}$")

WELCOME = ("Assalomu alaykum! <b>Umarjonning</b> rus tili botiga xush kelibsiz 🇷🇺\n\n"
           "Rus tilini o'rganishni aynan bugun boshlang — har kuni 10 daqiqa mashq "
           "bir oyda katta natija beradi. Bu yerda 6 ta padejni kundalik gaplar orqali, "
           "test shaklida mashq qilasiz va natijangizni foizda ko'rasiz.\n\n"
           "Boshlash uchun ro'yxatdan o'ting.\n<b>Ism va familiyangizni yozing:</b>")
APPROVED = ("Ruxsat berildi! 🎉\n\n"
            "Endi rus tilini o'rganishni hoziroq boshlang. Padejni tanlang — 20 ta savol, "
            "oxirida natija foizda va xatolaringiz tahlili.\n\n"
            "Har kuni ozgina mashq — katta natija. Начнём! 💪")
HELP = ("<b>Buyruqlar</b>\n/start — boshlash\n/eslatma — kunlik eslatmani yoqish/o'chirish\n/myid — Telegram ID raqamingiz")
ADMIN_HELP = "\n\n<b>Admin</b>\n/kutayotganlar — ruxsat kutayotganlar ro'yxati"


def is_admin(uid: int) -> bool:
    return uid in config.ADMIN_IDS


def card(u: User, ref_name: str = "") -> str:
    un = f"@{esc(u.username)}" if u.username else "—"
    return (f"<b>Yangi so'rov</b>\nIsm: {esc(u.full_name)}\nTelefon: {esc(u.phone)}\n"
            f"Telegram: {esc(u.name)} ({un})\nID: <code>{u.tg_id}</code>"
            + (f"\nTaklif qilgan: {esc(ref_name)}" if ref_name else ""))


def ref_name(s, u: User) -> str:
    if not u.ref:
        return ""
    r = s.get(User, u.ref)
    return (r.full_name or r.name) if r else ""


def decide_kb(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ Ruxsat berish", callback_data=f"ok:{uid}"),
                                                  InlineKeyboardButton(text="❌ Rad etish", callback_data=f"no:{uid}")]])


async def start(m: Message, command: CommandObject | None = None) -> None:
    fu = m.from_user
    arg = (command.args or "") if command else ""
    with Session(engine) as s, s.begin():
        u = get_or_create(s, fu.id, fu.first_name or "")
        u.username = (fu.username or "")[:64]
        if arg.startswith("ref_") and arg[4:].isdigit() and not u.ref and int(arg[4:]) != fu.id and u.status in ("new", "name"):
            u.ref = int(arg[4:])
        st = u.status
        if st in ("new", "rejected_retry"):
            u.status = "name"
            st = "name"
    if st == "approved":
        if config.webapp_url():
            try:
                await m.bot.set_chat_menu_button(chat_id=fu.id, menu_button=MenuButtonWebApp(
                    text="Testlar", web_app=WebAppInfo(url=config.webapp_url())))
            except Exception:
                pass
        await m.answer("Qaytganingiz bilan! Bugun ham bitta padejni mashq qilamizmi? 💪", reply_markup=open_kb())
    elif st == "pending":
        await m.answer("So'rovingiz ko'rib chiqilmoqda. Ruxsat berilishi bilan xabar yuboraman.")
    elif st == "rejected":
        await m.answer("Kechirasiz, sizga hozircha ruxsat berilmagan.")
    elif st == "phone":
        await m.answer("Telefon raqamingizni yuboring — pastdagi tugmani bosing.", reply_markup=PHONE_KB)
    else:
        await m.answer(WELCOME, reply_markup=ReplyKeyboardRemove())


async def myid(m: Message) -> None:
    await m.answer(f"Sizning Telegram ID raqamingiz: <code>{m.from_user.id}</code>")


async def help_(m: Message) -> None:
    await m.answer(HELP + (ADMIN_HELP if is_admin(m.from_user.id) else ""))


async def toggle(m: Message) -> None:
    with Session(engine) as s, s.begin():
        u = get_or_create(s, m.from_user.id)
        if u.status != "approved":
            on = None
        else:
            u.remind = not u.remind
            on = u.remind
    if on is None:
        await m.answer("Avval ro'yxatdan o'ting: /start")
    else:
        await m.answer(f"Kunlik eslatma {'yoqildi — har kuni soat ' + str(config.REMIND_HOUR) + ':00 da yozaman' if on else 'o‘chirildi. Yana yoqish: /eslatma'}.")


async def list_pending(m: Message) -> None:
    if not is_admin(m.from_user.id):
        return
    with Session(engine) as s:
        us = pending(s)
        cards = [(card(u), u.tg_id) for u in us]
    if not cards:
        await m.answer("Ruxsat kutayotganlar yo'q.")
    for text, uid in cards[:30]:
        await m.answer(text, reply_markup=decide_kb(uid))


async def contact(m: Message, bot: Bot) -> None:
    c = m.contact
    if c.user_id and c.user_id != m.from_user.id:
        await m.answer("Iltimos, o'zingizning raqamingizni yuboring — pastdagi tugmani bosing.", reply_markup=PHONE_KB)
        return
    await _got_phone(m, bot, c.phone_number)


async def text(m: Message, bot: Bot) -> None:
    with Session(engine) as s, s.begin():
        u = get_or_create(s, m.from_user.id, m.from_user.first_name or "")
        st = u.status
        if st == "name":
            name = " ".join((m.text or "").split())[:128]
            if len(name) < 2 or name.startswith("/"):
                st = "bad_name"
            else:
                u.full_name = name
                u.status = "phone"
    if st == "bad_name":
        await m.answer("Ism va familiyangizni yozing, masalan: Ali Valiyev")
    elif st == "name":
        await m.answer("Rahmat! Endi <b>telefon raqamingizni</b> yuboring — pastdagi tugmani bosing.", reply_markup=PHONE_KB)
    elif st == "phone":
        if PHONE_RE.match((m.text or "").strip()):
            await _got_phone(m, bot, m.text.strip())
        else:
            await m.answer("Raqamni pastdagi tugma orqali yuboring yoki +998 90 123 45 67 ko'rinishida yozing.", reply_markup=PHONE_KB)
    else:
        await start(m)


async def _got_phone(m: Message, bot: Bot, phone: str) -> None:
    phone = phone if phone.startswith("+") else "+" + phone.lstrip()
    with Session(engine) as s, s.begin():
        u = get_or_create(s, m.from_user.id, m.from_user.first_name or "")
        if u.status != "phone":
            return await start(m)
        u.phone = phone[:32]
        u.status = "pending"
        info = card(u, ref_name(s, u))
    await m.answer("Rahmat! So'rovingiz yuborildi. Ruxsat berilishi bilan sizga xabar keladi.",
                   reply_markup=ReplyKeyboardRemove())
    for aid in config.ADMIN_IDS:
        try:
            await bot.send_message(aid, info, reply_markup=decide_kb(m.from_user.id))
        except Exception:
            pass


async def apply_decision(bot: Bot, uid: int, approve: bool) -> bool:
    """Ruxsat berish / rad etish (bot tugmasi va admin panel uchun umumiy)."""
    with Session(engine) as s, s.begin():
        u = s.get(User, uid)
        if u is None:
            return False
        u.status = "approved" if approve else "rejected"
    try:
        if approve:
            await bot.send_message(uid, APPROVED, reply_markup=open_kb())
            if config.webapp_url():
                await bot.set_chat_menu_button(chat_id=uid, menu_button=MenuButtonWebApp(
                    text="Testlar", web_app=WebAppInfo(url=config.webapp_url())))
        else:
            await bot.send_message(uid, "Kechirasiz, sizga hozircha ruxsat berilmadi.")
            await bot.set_chat_menu_button(chat_id=uid, menu_button=MenuButtonCommands())
    except Exception:
        pass
    return True


async def decide(q: CallbackQuery, bot: Bot) -> None:
    if not is_admin(q.from_user.id):
        await q.answer("Bu tugma faqat admin uchun", show_alert=True)
        return
    act, _, uid = (q.data or "").partition(":")
    if not uid.lstrip("-").isdigit():
        await q.answer()
        return
    uid = int(uid)
    with Session(engine) as s:
        u = s.get(User, uid)
        if u is None:
            await q.answer("Foydalanuvchi topilmadi", show_alert=True)
            return
        info = card(u, ref_name(s, u)).replace("Yangi so'rov", "So'rov")
    await apply_decision(bot, uid, act == "ok")
    verdict = "✅ Ruxsat berildi" if act == "ok" else "❌ Rad etildi"
    try:
        await q.message.edit_text(f"{info}\n\n<b>{verdict}</b> — {esc(q.from_user.first_name or '')}")
    except Exception:
        pass
    await q.answer(verdict)


def make() -> tuple[Bot, Dispatcher]:
    bot = Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    r = Router()
    r.message.register(start, CommandStart())
    r.message.register(myid, Command("myid"))
    r.message.register(help_, Command("help"))
    r.message.register(toggle, Command("eslatma"))
    r.message.register(list_pending, Command("kutayotganlar"))
    r.message.register(contact, F.contact)
    r.message.register(text, F.text)
    r.callback_query.register(decide, F.data.regexp(r"^(ok|no):-?\d+$"))
    dp.include_router(r)
    return bot, dp


async def setup_bot(bot: Bot) -> None:
    await bot.set_my_commands([BotCommand(command="start", description="Boshlash"),
                               BotCommand(command="eslatma", description="Kunlik eslatma: yoqish/o'chirish"),
                               BotCommand(command="help", description="Yordam")])
    for call in (lambda: bot.set_my_name(name="Umarjon | Rus tili"),
                 lambda: bot.set_my_short_description(short_description="Rus tili padejlari: kundalik gaplarda test, natija foizda."),
                 lambda: bot.set_my_description(description="Umarjonning rus tili boti. 6 ta padej bo'yicha kundalik gaplarda test: "
                                                "har padejdan 20 ta savol, natija foizda va xatolar tahlili. Rus tilini bugundan boshlang!")):
        try:
            await call()
        except Exception:
            pass

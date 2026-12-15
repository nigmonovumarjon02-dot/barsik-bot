# Барсик — rus tili o'rgatadigan Telegram bot

Foydalanuvchi mushukcha Барсикни rus tilidagi savollarga javob berib boqadi va o'stiradi. Ichida 345 ta so'z va ibora bor, ular 23 kunga bo'lingan.

## Bot qanday ishlaydi

1. Foydalanuvchi `/start` bosadi, ism-familiyasini yozadi va telefon raqamini yuboradi.
2. Adminga (sizga) xabar keladi: ism, telefon va **✅ Ruxsat berish / ❌ Rad etish** tugmalari.
3. Ruxsat berilsa, foydalanuvchiga «Барсикни очиш» tugmasi chiqadi. Ruxsatsiz ilova ochilmaydi, server ham ma'lumot bermaydi.
4. Har kuni soat 19:00 da (Toshkent vaqti) o'sha kuni kirmaganlarga eslatma boradi.

**Buyruqlar:**
- `/start` — boshlash
- `/eslatma` — eslatmani yoqish/o'chirish
- `/myid` — Telegram ID raqamni bilish
- `/kutayotganlar` — faqat admin uchun: ruxsat kutayotganlar ro'yxati

## Tuzilishi

| Fayl | Nima |
| --- | --- |
| `bot.py` | bot: ro'yxatdan o'tish, ruxsat berish, buyruqlar |
| `main.py` | server: webhook, mini-ilova, `/api/state`, `/cron/remind` |
| `auth.py` | mini-ilovadan kelgan ma'lumotni Telegram imzosi bilan tekshirish |
| `db.py` | ma'lumotlar bazasi (foydalanuvchilar va o'yin holati) |
| `index.html` | mini-ilova (Барсик o'yini) |
| `render.yaml` | Render'ga bir bosishda o'rnatish sozlamasi |
| `.github/workflows/cron.yml` | har 14 daqiqada serverni uyg'otish va eslatmalarni yuborish |

## Bepul o'rnatish (Render + Neon + GitHub)

**Kerak bo'ladigan sozlamalar:**

| Nomi | Qayerdan olinadi |
| --- | --- |
| `BOT_TOKEN` | @BotFather → `/newbot` |
| `DATABASE_URL` | Neon → loyiha → Connection string |
| `ADMIN_IDS` | botga `/myid` yozing yoki @userinfobot'dan oling |
| `WEBHOOK_SECRET`, `CRON_KEY` | Render o'zi yaratadi |

**O'rnatish:**

1. **GitHub:** shu kodni o'z repozitoriyangizga yuklang.
2. **Neon** (neon.com, GitHub orqali kiring): yangi loyiha yarating va **Connection string** manzilini nusxalang.
3. **Render** (render.com, GitHub orqali kiring):
   - **New → Blueprint** ni bosib, repozitoriyni tanlang.
   - `BOT_TOKEN`, `DATABASE_URL` va `ADMIN_IDS` ni kiriting.
   - **Apply** ni bosing.
4. Bir necha daqiqadan keyin server manzili chiqadi, masalan `https://barsik-bot.onrender.com`. Bot webhook'ni o'zi ulaydi.
5. **GitHub → Settings → Secrets and variables → Actions** bo'limiga ikkita secret qo'shing:
   - `BOT_URL` — Render bergan manzil;
   - `CRON_KEY` — Render → Environment bo'limidagi `CRON_KEY` qiymati.

## Bilib qo'ying

- Bepul Render 15 daqiqa ishlatilmasa uxlaydi va qayta yonishi taxminan 1 daqiqa oladi. `cron.yml` uni har 14 daqiqada uyg'otib turadi. GitHub jadvalli ishlarni ba'zan kechiktiradi, 60 kun o'zgarishsiz turgan repozitoriyda esa ularni o'chirib qo'yishi mumkin.
- Ma'lumotlar Neon bazasida turadi, server qayta yonganda yo'qolmaydi.
- Bazada foydalanuvchilarning ismi va telefon raqami saqlanadi. Ularni boshqalarga bermang.
- Tokenni hech kimga yubormang. Token tarqalib ketsa, @BotFather → `/revoke` orqali yangisini oling.
- Foydalanuvchi ko'paysa, Render'da pullik tarifga o'ting (Starter): server uxlamaydi.

## Kompyuterda sinash

```bash
pip install -r requirements.txt
cp .env.example .env       # BOT_TOKEN va ADMIN_IDS ni to'ldiring, BASE_URL bo'sh qolsin
set -a; . ./.env; set +a
uvicorn main:app --port 8000
```

`BASE_URL` bo'sh bo'lsa, bot polling rejimida ishlaydi. Mini-ilova faqat https manzilda ochiladi, shuning uchun uni to'liq sinash uchun serverga qo'yish kerak.

## Inkassa bot (shu serverda alohida bot)

`inkassa/` papkasida — Safia filiallari inkassatsiya faylini (`инкасса DD,MM.xlsx`) tayyorlaydigan ikkinchi bot.
Barsik'dan alohida token, alohida webhook (`/inkassa/webhook`) va bazada alohida jadvallar (`inkassa_*`) bilan ishlaydi.
`INKASSA_BOT_TOKEN` berilmasa, inkassa o'chiq turadi va Barsik'ka hech narsa ta'sir qilmaydi.

**Sozlamalar (Render → Environment):**

| Nomi | Nima |
| --- | --- |
| `INKASSA_BOT_TOKEN` | inkassa botining tokeni (@BotFather) — majburiy |
| `INKASSA_OWNER_ID` | ixtiyoriy: egasining Telegram ID si (bo'lmasa, birinchi /start bosgan egasi bo'ladi) |
| `INKASSA_SAFIA_BOT` | ixtiyoriy: Safia Finance botining @username'i |
| `INKASSA_SANALAR` | ixtiyoriy: nechta oxirgi sana tugma bo'lib chiqsin (standart 5) |

**Ishlash tartibi:** ro'yxatdan o'tish (ism → telefon → egasi ✅/❌) → /start → sana → «… йук / … кушилади» →
«N ta filial bor» → kechagi bilan solishtirib tasdiq → ✅ → fayl (nusxasi egasiga).
Reportlar Telegram Business (Safia Finance chati) orqali yoki egasi botga forward qilsa saqlanadi.
Qoidalar: `inkassa/logic.py` boshida (`DOIMIY_OLIB_TASHLASH`, `DOIMIY_QOSHISH`).

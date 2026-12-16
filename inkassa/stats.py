"""Inkassa statistikasi: oylik jadval, qarzdor kunlar, summalar, kechikishlar, harakatlar.

Holatlar (filial × kun):
  ok      — o'sha kuni topshirgan
  ertasi  — ertasi kuni qo'shilgan (regionlar uchun normal, kechikish hisoblanmaydi)
  kech    — 2+ kun keyin qo'shilgan
  nol     — faylda bor, lekin summasi 0 (kassa yopilmagan)
  yoq     — odatda topshiradi, lekin o'sha kunning puli hali hech qayerda yo'q (QARZDOR)
  kutish  — hali erta (oxirgi tasdiqlangan kundan 2 kun o'tmagan)
  ""      — filial o'sha kuni umuman yo'q / ma'lumot yo'q
"""
from __future__ import annotations

import calendar
import io
from collections import defaultdict
from datetime import date, timedelta

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from . import store

KUTISH_KUN = 2   # shuncha kun o'tmaguncha "qarzdor" demaymiz (regionlar ertasi kuni topshiradi)
FAOL_ULUSH = 0.5  # oyning tasdiqlangan kunlarining kamida yarmida topshirgan filial — "faol"


def oy_chegara(yil: int, oy: int) -> tuple[date, date]:
    return date(yil, oy, 1), date(yil, oy, calendar.monthrange(yil, oy)[1])


def oylik(yil: int, oy: int) -> dict:
    boshi, oxiri = oy_chegara(yil, oy)
    kunlar = store.kunlar(boshi, oxiri)
    tasdiq = {k.sana for k in kunlar}
    # Oxirgi tasdiqlangan kun (keyingi oyga o'tgan bo'lsa ham) — kutish muddati uchun
    keyingi = store.kunlar(boshi, oxiri + timedelta(days=10))
    oxirgi = max((k.sana for k in keyingi), default=None)
    qatorlar = store.qatorlar(boshi, oxiri)
    harakat = store.harakatlar(boshi, oxiri + timedelta(days=10))

    nomlar: dict[str, str] = {}
    kun_qator: dict[tuple[str, date], list] = defaultdict(list)
    for q in qatorlar:
        nomlar.setdefault(q.kod, q.tochka)
        kun_qator[(q.kod, q.sana)].append(q)
    ochirilgan = {(h.kod, h.sana) for h in harakat if h.turi == "ochirildi"}
    for h in harakat:
        nomlar.setdefault(h.kod, h.tochka)

    sanalar = [boshi + timedelta(days=i) for i in range((oxiri - boshi).days + 1)]
    sanalar = [d for d in sanalar if d in tasdiq or any(k[1] == d for k in kun_qator)]

    def holat(kod: str, d: date) -> tuple[str, int]:
        qs = kun_qator.get((kod, d), [])
        pul = [q for q in qs if q.summa != 0]
        if pul:
            kech = min((q.kun - d).days for q in pul)
            return ("ok" if kech <= 0 else "ertasi" if kech == 1 else "kech"), sum(q.summa for q in pul)
        if qs:
            return "nol", 0
        return ("yoq_" if (kod, d) in ochirilgan else ""), 0

    # Bir kunning puli ikki xil faylda kelgan bo'lsa — takror
    takror = []
    for (kod, d), qs in kun_qator.items():
        fayllar = sorted({q.kun for q in qs if q.summa != 0})
        if len(fayllar) > 1:
            takror.append({"kod": kod, "tochka": nomlar[kod], "sana": d.isoformat(),
                           "fayllar": [f.isoformat() for f in fayllar],
                           "summa": sum(q.summa for q in qs if q.summa != 0)})

    filiallar = []
    qarzdor = []
    kechikish = []
    kunlik = defaultdict(int)
    for kod in sorted(nomlar):
        kataklar = {}
        topshirgan = 0
        for d in sanalar:
            h, summa = holat(kod, d)
            kunlik[d.isoformat()] += summa
            if h in ("ok", "ertasi", "kech"):
                topshirgan += 1
            kataklar[d] = [h, summa]
        faol = tasdiq and topshirgan >= max(1, FAOL_ULUSH * len([d for d in sanalar if d in tasdiq]))
        n_ertasi = n_kech = 0
        for d in sanalar:
            h = kataklar[d][0]
            if h in ("", "yoq_", "nol") and d in tasdiq and (faol or h == "yoq_"):
                if oxirgi and (oxirgi - d).days >= KUTISH_KUN:
                    kataklar[d][0] = "yoq"
                    qarzdor.append({"kod": kod, "tochka": nomlar[kod], "sana": d.isoformat(),
                                    "kun_otdi": (oxirgi - d).days,
                                    "sabab": "«йук» deb yozilgan, keyin qo'shilmagan" if h == "yoq_"
                                    else "summa 0 (kassa yopilmagan), keyin qo'shilmagan" if h == "nol"
                                    else "reportda yo'q va keyin qo'shilmagan"})
                elif h != "nol":
                    kataklar[d][0] = "kutish"
            elif h == "yoq_":
                kataklar[d][0] = ""
            n_ertasi += h == "ertasi"
            n_kech += h == "kech"
        if n_ertasi or n_kech:
            kechikish.append({"kod": kod, "tochka": nomlar[kod], "ertasi": n_ertasi, "kech": n_kech})
        filiallar.append({"kod": kod, "tochka": nomlar[kod], "jami": sum(v[1] for v in kataklar.values()),
                          "kataklar": [kataklar[d] for d in sanalar]})

    oldingi = (boshi - timedelta(days=1))
    o_boshi, o_oxiri = oy_chegara(oldingi.year, oldingi.month)
    oldingi_jami = sum(q.summa for q in store.qatorlar(o_boshi, o_oxiri))

    qoshilganlar = [{"kun": q.kun.isoformat(), "sana": q.sana.isoformat(), "tochka": q.tochka, "summa": q.summa,
                     "turi": q.turi} for q in qatorlar if q.turi in ("qoshilgan", "kechagidan")]
    harakatlar = sorted(
        [{"kun": h.kun.isoformat(), "sana": h.sana.isoformat(), "tochka": h.tochka, "summa": h.summa,
          "turi": h.turi} for h in harakat if boshi <= h.kun <= oxiri] + qoshilganlar,
        key=lambda x: (x["kun"], x["turi"], x["tochka"]), reverse=True)

    return {
        "oy": f"{yil:04d}-{oy:02d}",
        "sanalar": [d.isoformat() for d in sanalar],
        "tasdiqlangan": sorted(d.isoformat() for d in tasdiq),
        "kunlar": [{"sana": k.sana.isoformat(), "hujjatlar": k.hujjatlar, "filiallar": k.filiallar, "jami": k.jami,
                    "tasdiqlagan": k.tasdiqlagan} for k in kunlar],
        "filiallar": filiallar,
        "qarzdor": sorted(qarzdor, key=lambda x: (x["sana"], x["kod"])),
        "takror": sorted(takror, key=lambda x: (x["sana"], x["kod"])),
        "kechikish": sorted(kechikish, key=lambda x: (-x["kech"], -x["ertasi"])),
        "kunlik": [{"sana": d.isoformat(), "summa": kunlik[d.isoformat()]} for d in sanalar],
        "jami": sum(f["jami"] for f in filiallar),
        "oldingi_jami": oldingi_jami,
        "harakatlar": harakatlar,
    }


def qarzdorlar_matni(yil: int, oy: int, limit: int = 15) -> str:
    q = oylik(yil, oy)["qarzdor"]
    if not q:
        return ""
    lines = [f"  • {x['tochka']} — {x['sana'][8:10]}.{x['sana'][5:7]} ({x['kun_otdi']} kun o'tdi)" for x in q[:limit]]
    if len(q) > limit:
        lines.append(f"  … yana {len(q) - limit} ta — statistikada")
    return f"⚠️ Topshirilmay qolgan kunlar ({len(q)}):\n" + "\n".join(lines)


BELGI = {"ok": "✓", "ertasi": "⏩", "kech": "⏩", "nol": "0", "yoq": "✗", "kutish": "…", "": ""}
RANG = {"ok": "C6EFCE", "ertasi": "DDEBF7", "kech": "FFEB9C", "nol": "EDEDED", "yoq": "FFC7CE", "kutish": "F2F2F2"}


def excel(yil: int, oy: int) -> bytes:
    st = oylik(yil, oy)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Jadval"
    sanalar = st["sanalar"]
    ws.append(["Точка"] + [f"{s[8:10]}.{s[5:7]}" for s in sanalar] + ["Jami"])
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center")
    acc = '_-* #,##0_-;\\-* #,##0_-;_-* "-"??_-;_-@_-'
    for f in st["filiallar"]:
        ws.append([f["tochka"]] + [k[1] if k[0] in ("ok", "ertasi", "kech") else BELGI[k[0]] for k in f["kataklar"]]
                  + [f["jami"]])
        r = ws.max_row
        for i, k in enumerate(f["kataklar"]):
            c = ws.cell(r, i + 2)
            if k[0] in RANG:
                c.fill = PatternFill("solid", fgColor=RANG[k[0]])
            c.number_format = acc
            c.alignment = Alignment(horizontal="right")
        ws.cell(r, len(sanalar) + 2).number_format = acc
    ws.column_dimensions["A"].width = 30
    ws.freeze_panes = "B2"

    q = wb.create_sheet("Qarzdor kunlar")
    q.append(["Точка", "Sana", "Necha kun o'tdi", "Sabab"])
    for x in st["qarzdor"]:
        q.append([x["tochka"], f"{x['sana'][8:10]}.{x['sana'][5:7]}.{x['sana'][:4]}", x["kun_otdi"], x["sabab"]])
    q.column_dimensions["A"].width = 30
    q.column_dimensions["D"].width = 40

    if st["takror"]:
        t = wb.create_sheet("Ikki marta kirgan")
        t.append(["Точка", "Qaysi kunning puli", "Qaysi fayllarda", "Summa"])
        for x in st["takror"]:
            t.append([x["tochka"], x["sana"], ", ".join(x["fayllar"]), x["summa"]])
            t.cell(t.max_row, 4).number_format = acc
        t.column_dimensions["A"].width = 30
        t.column_dimensions["C"].width = 26

    h = wb.create_sheet("Harakatlar")
    h.append(["Fayl kuni", "Qaysi kunning puli", "Точка", "Nima", "Summa"])
    nom = {"ochirildi": "O'chirildi (йук)", "qoshilgan": "Qo'shildi (кушилади)", "kechagidan": "Kechagidan 0 bilan",
           "vnesenie": "Внесение minus"}
    for x in st["harakatlar"]:
        h.append([x["kun"], x["sana"], x["tochka"], nom.get(x["turi"], x["turi"]), x["summa"]])
        h.cell(h.max_row, 5).number_format = acc
    h.column_dimensions["C"].width = 30
    h.column_dimensions["D"].width = 24

    k = wb.create_sheet("Kunlar")
    k.append(["Sana", "Filiallar", "Hujjatlar", "Jami", "Tasdiqlagan"])
    for x in st["kunlar"]:
        k.append([x["sana"], x["filiallar"], x["hujjatlar"], x["jami"], x["tasdiqlagan"]])
        k.cell(k.max_row, 4).number_format = acc
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()

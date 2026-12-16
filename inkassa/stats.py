"""Inkassa statistikasi: topshirilmaganlar (kecha topshirgan, bugun yo'q), kunlik jami, harakatlar, Excel."""
from __future__ import annotations

import calendar
import io
from collections import defaultdict
from datetime import date, timedelta

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from . import store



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

    # Bir kunning puli ikki xil faylda kelgan bo'lsa — takror
    takror = []
    for (kod, d), qs in kun_qator.items():
        fayllar = sorted({q.kun for q in qs if q.summa != 0})
        if len(fayllar) > 1:
            takror.append({"kod": kod, "tochka": nomlar[kod], "sana": d.isoformat(),
                           "fayllar": [f.isoformat() for f in fayllar],
                           "summa": sum(q.summa for q in qs if q.summa != 0)})

    # Topshirilmaganlar: oldingi tasdiqlangan kunda topshirgan, shu kunning puli esa hali hech qaysi faylda yo'q.
    # Keyin (ertasi kuni yoki boshqa kuni) qo'shilsa — ro'yxatdan o'zi chiqib ketadi.
    pul_bor = {k for k, qs in kun_qator.items() if any(q.summa != 0 for q in qs)}
    nol_bor = {k for k, qs in kun_qator.items() if qs and not any(q.summa != 0 for q in qs)}
    tasdiq_sort = sorted(tasdiq)
    oldingi_kun = {d: (tasdiq_sort[i - 1] if i else None) for i, d in enumerate(tasdiq_sort)}
    # oyning birinchi tasdiqlangan kuni uchun — o'tgan oyning oxirgi kuni bilan solishtiramiz
    if tasdiq_sort:
        oldin = store.kunlar(boshi - timedelta(days=10), boshi - timedelta(days=1))
        if oldin:
            oldingi_kun[tasdiq_sort[0]] = oldin[-1].sana
            for q in store.qatorlar(oldin[-1].sana, oldin[-1].sana):
                nomlar.setdefault(q.kod, q.tochka)
                kun_qator[(q.kod, q.sana)].append(q)
                if q.summa != 0:
                    pul_bor.add((q.kod, q.sana))
    qarzdor = []
    for d in tasdiq_sort:
        kecha = oldingi_kun.get(d)
        if not kecha:
            continue
        for kod in sorted({k for (k, dd) in pul_bor if dd == kecha}):
            if (kod, d) in pul_bor:
                continue
            sabab = ("«йук» deb yozilgan" if (kod, d) in ochirilgan
                     else "summa 0 (kassa yopilmagan)" if (kod, d) in nol_bor
                     else "reportda yo'q")
            qarzdor.append({"kod": kod, "tochka": nomlar.get(kod, kod), "sana": d.isoformat(),
                            "kun_otdi": (oxirgi - d).days if oxirgi else 0, "sabab": sabab})

    kunlik = defaultdict(int)
    filial_jami = defaultdict(int)
    for (kod, d), qs in kun_qator.items():
        if boshi <= d <= oxiri:
            for q in qs:
                kunlik[d.isoformat()] += q.summa
                filial_jami[kod] += q.summa
    filiallar = [{"kod": k, "tochka": nomlar[k], "jami": filial_jami[k]} for k in sorted(filial_jami)]
    kechikish = []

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
    lines = [f"  • {x['sana'][8:10]}.{x['sana'][5:7]} — {x['tochka']}: {x['sabab']}" for x in q[:limit]]
    if len(q) > limit:
        lines.append(f"  … yana {len(q) - limit} ta — statistikada")
    return f"⚠️ Topshirilmaganlar ({len(q)}):\n" + "\n".join(lines)


BELGI = {"ok": "✓", "ertasi": "⏩", "kech": "⏩", "nol": "0", "yoq": "✗", "kutish": "…", "": ""}
RANG = {"ok": "C6EFCE", "ertasi": "DDEBF7", "kech": "FFEB9C", "nol": "EDEDED", "yoq": "FFC7CE", "kutish": "F2F2F2"}


def excel(yil: int, oy: int) -> bytes:
    st = oylik(yil, oy)
    wb = openpyxl.Workbook()
    acc = '_-* #,##0_-;\\-* #,##0_-;_-* "-"??_-;_-@_-'
    ws = wb.active
    ws.title = "Kunlar"
    ws.append(["Sana", "Filiallar", "Hujjatlar", "Jami", "Tasdiqlagan"])
    for x in st["kunlar"]:
        ws.append([x["sana"], x["filiallar"], x["hujjatlar"], x["jami"], x["tasdiqlagan"]])
        ws.cell(ws.max_row, 4).number_format = acc
    for c in ws[1]:
        c.font = Font(bold=True)
    ws.column_dimensions["E"].width = 22

    q = wb.create_sheet("Topshirilmaganlar")
    q.append(["Точка", "Qaysi kun topshirilmadi", "Necha kun o'tdi", "Sabab"])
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

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()

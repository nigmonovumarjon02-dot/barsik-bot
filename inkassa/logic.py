"""Inkassatsiya faylini yig'ish logikasi.

Qoidalar:
1. DOIMIY_OLIB_TASHLASH filiallari har doim olib tashlanadi.
2. DOIMIY_QOSHISH filiallari reportda bo'lmasa, 0 summa bilan qo'shiladi.
3. Filiallar soni inkassator aytgan "spisok" sonidan kam bo'lsa, kechagi report bilan
   solishtirib, yetishmaganlari 0 summa bilan qo'shiladi (kechagi summa olinmaydi).
4. Inkassator "йук" degan filiallar o'chiriladi.
5. "кушилади" deganlar pastga qo'shiladi: summa yozilgan bo'lsa o'sha summa,
   bo'lmasa o'sha kunning reportidan (smenalar bitta qatorga jamlanadi).
6. Hujjatlar soni (filiallar + qo'shilganlar) inkassatorning итого si bilan tekshiriladi.
7. "Точка" bo'yicha A->Я saralanadi, takrorlar qizil, filtr, oxirida Итого.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl
from openpyxl.formatting.rule import Rule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.styles.differential import DifferentialStyle

DOIMIY_OLIB_TASHLASH = {"W052", "W069", "W088", "W218", "W227", "W777"}

# Vaqtincha yopiq filiallar: kod -> qaysi sanadan yana ochiladi. Shu sanagacha bot ularni
# "kechagidan qo'shilsinmi" deb so'ramaydi, statistikada «Не сдано» ga chiqarmaydi,
# inkassator «... йук» deb yozsa — jim qabul qiladi. Egasi /yopiq, /ochiq bilan o'zgartiradi.
VAQTINCHA_YOPIQ: dict[str, date] = {
    "W055": date(2027, 1, 17),   # Инха
    "W053": date(2027, 1, 17),   # Гёте
    "W063": date(2027, 1, 17),   # Сингапурский
    "W086": date(2027, 1, 17),   # МГИМО
}


# Vnesenie ayirilmaydigan kunlar (masalan bazadagi xato tufayli «Смены»da vnesenie ko'payib ketgan kun).
# Egasi /vnesenie buyrug'i bilan o'zgartiradi.
VNESENIE_YOQ: set[date] = {date(2026, 12, 27)}

# «Faqat ro'yxat» kunlari: faylga faqat inkassator yuborgan filiallar tushadi (report qolgani, kechagidan,
# doimiy qo'shiladiganlar chiqmaydi). Egasi /royxat buyrug'i bilan o'zgartiradi.
FAQAT_ROYXAT: set[date] = {date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 30), date(2026, 12, 31)}
# Shu kunlarda topshiradigan filiallar (egasi bergan ro'yxat). Reportda bo'lmasa — «Qo'shamiz/Qo'shmaymiz» so'raladi.
FAQAT_FILIALLAR: dict[str, str] = {k: v for k, v in (x.split(" ", 1) for x in """\
W055 W055 S Инха
W086 W086 S МГИМО
W107 W107 Пекарня Алайский
W111 W111 S mini Бузбазар
W116 W116 S mini Карасу 6
W119 W119 S Фестиваль-1
W122 W122 S mini Сергели
W124 W124 S Сити Молл экс
W134 W134 S Лутфи экспресс
W158 W158 S Северный Вокзал
W164 W164 S mini Чорсу
W165 W165 Пекарня ККамыш 1/2
W172 W172 S Заркайнар
W202 W202 S Аэропорт Arrivals
W210 W210 S Алпомиш
W212 W212 S Центрбанк
W219 W219 S mini М.Горький
W224 W224 S Аэропорт Check in
W234 W234 Safia express Авиакасса
W108 W108 Талабалар экспресс
W236 W236 S Айбек экспресс""".splitlines())}
SALOM = {"ассалому", "алайкум", "алейкум", "салом", "assalomu", "alaykum", "salom", "здравствуйте", "привет",
         "добрый", "день", "рахмат", "спасибо", "raxmat", "rahmat", "хоп", "ok", "ок"}


def nom_raqam_tuzat(nom: str, summa: int | None, nomlar: list[str]) -> tuple[str, int | None]:
    """«Янги Куйлюк 5 кушилади 305 931» summasi «5 305 931» bo'lib o'qilgan bo'lishi mumkin:
    filial nomi raqam bilan tugasa («... Куйлюк 5») va shu nom aniq mos kelsa, raqamni nomga qaytaramiz."""
    if summa is None or summa < 0:
        return nom, summa
    bez = lambda x: norm(re.sub(r"^\s*([SsСс]\s+)?(mini\s+)?", "", x, flags=re.I))
    aniq = lambda n: any(bez(name_part(t)) == bez(n) or norm(t) == norm(n) for t in nomlar)
    if aniq(nom):
        return nom, summa
    s = str(summa)
    for k in (1, 2, 3):
        bosh, qolgan = s[:k], s[k:]
        if len(qolgan) >= 3 and len(qolgan) % 3 == 0 and aniq(f"{nom} {bosh}"):
            return f"{nom} {bosh}", int(qolgan)
    return nom, summa


def royxat_nomi(xom: str) -> str:
    """«• 28.12 W012 S Ганга 5 000 000 so'm» -> «W012 S Ганга»"""
    t = re.sub(r"^[\s•·●▪►>*\-–—\d.)]*(?=\D)", "", xom.strip()) if re.match(r"^\s*\d+[.)]\s", xom) else xom
    t = re.sub(r"^[\s•·●▪►>*\-–—]+", "", t)
    t = re.sub(r"^" + SANA_RE + r"\s*", "", t)
    t = re.sub(r"\s*[-–—:]?\s*[-−–]?\d[\d\s.,]*\s*(so'm|сум|сўм)?\s*$", "", t)
    return t.strip(" .,;:-–—")


def yopiq_kodlar(d: date) -> set[str]:
    return {k for k, ochiladi in VAQTINCHA_YOPIQ.items() if d < ochiladi}
DOIMIY_QOSHISH = {"W124": "W124 S Сити Молл экс"}


# ---------------------------------------------------------------- nomlar
def norm(s: str) -> str:
    s = s.lower()
    for a, b in (("ы", "и"), ("й", "и"), ("ё", "е"), ("ў", "у"), ("қ", "к"),
                 ("ғ", "г"), ("ҳ", "х"), ("ъ", ""), ("ь", ""), ("-", " "), ("‘", ""), ("'", "")):
        s = s.replace(a, b)
    return re.sub(r"\s+", " ", s).strip()


def code(tochka: str) -> str:
    return tochka.split()[0]


def name_part(tochka: str) -> str:
    """'W161 S Чирчик Юсупов' -> 'Чирчик Юсупов', 'W111 s mini Бузбазар' -> 'mini Бузбазар'."""
    return re.sub(r"^W\d+\s+(S\s+)?", "", tochka, flags=re.I)


def find_branch(name: str, tochkalar: list[str]) -> list[str]:
    """Inkassator yozgan nom bo'yicha filialni topadi. Avval to'liq mos, keyin 'mini'siz."""
    kod = re.match(r"^\s*(W\d+)\b", name, flags=re.I)
    if kod:  # «W119 S Фестиваль-1» yoki «W119» — kod bo'yicha
        return [t for t in tochkalar if code(t).upper() == kod.group(1).upper()]
    # «S Келес» / «С Келес» — kodsiz, lekin «S» prefiksi bilan yozilgan bo'lsa, prefiksni olib tashlaymiz
    n = norm(re.sub(r"^\s*[SsСс]\s+", "", name))
    exact = [t for t in tochkalar if norm(name_part(t)) == n]
    if exact:
        return exact
    toza = lambda t: norm(re.sub(r"^mini\s+", "", name_part(t), flags=re.I))
    mini = [t for t in tochkalar if toza(t) == n]
    if mini:
        return mini
    # Qisqa yozilgan bo'lsa: «Фестиваль» -> «Фестиваль-1». Faqat bittasi mos kelsa olinadi.
    bosh = [t for t in tochkalar if toza(t).startswith(n + " ") or toza(t).startswith(n)]
    if bosh:
        return bosh
    soz = [t for t in tochkalar if re.search(r"(^| )" + re.escape(n) + r"( |$)", toza(t))]
    if soz:
        return soz
    # 1-2 harf xato yozilgan bo'lsa (Центробанк -> Центрбанк): eng o'xshash bitta filial
    import difflib
    baho = sorted(((difflib.SequenceMatcher(None, n, toza(t)).ratio(), t) for t in tochkalar), reverse=True)
    if baho and baho[0][0] >= 0.85 and (len(baho) == 1 or baho[0][0] - baho[1][0] >= 0.08):
        return [baho[0][1]]
    return []


# ---------------------------------------------------------------- inkassator xabari
@dataclass
class Sorov:
    sana: date | None = None
    spisok: int | None = None
    yoq: list[str] = field(default_factory=list)
    qoshish: list[tuple[date, str, int | None]] = field(default_factory=list)
    itogo: int | None = None
    yoq_qator: list[str] = field(default_factory=list)       # yoq[i] qaysi qatordan olingan
    yoq_sana: list = field(default_factory=list)             # yoq[i] qatoridagi sana (yo'q bo'lsa None)
    qoshish_qator: list[str] = field(default_factory=list)   # qoshish[i] qaysi qatordan olingan
    oqilmadi: list[str] = field(default_factory=list)        # tushunilmagan qatorlar
    boshqa: list[str] = field(default_factory=list)          # hech qoidaga tushmagan (faqat-ro'yxat kunlarida filial nomi)

    def tayyor(self) -> bool:
        return self.sana is not None and self.itogo is not None


def _sana(s: str) -> date:
    q = [x for x in re.split(r"[.,/-]+", s.strip()) if x]
    d, m = int(q[0]), int(q[1])
    if len(q) > 2:
        y = int(q[2]) + (2000 if len(q[2]) == 2 else 0)
        return date(y, m, d)
    bugun = date.today()                      # yil yozilmagan: joriy yil (kelajak bo'lsa — o'tgan yil)
    r = date(bugun.year, m, d)
    return r if r <= bugun + timedelta(days=1) else date(bugun.year - 1, m, d)


# Summa: «6 170 000», «6.170.000», «6170000» — nom oxiridagi raqam («Сити Молл 1», «Карасу 6») qo'shilib ketmaydi
SUMMA_RE = r"[-−–]?\s?(?:\d{1,3}(?:[\s.,]\d{3})+|\d{4,})"
SANA_RE = r"(\d{1,2}[.,/-]+\d{1,2}(?:[.,/-]+\d{2,4})?)"   # 14.12.26, 14,12,26, 20,.12.2026, 18.12


def parse_xabar(matn: str, sorov: Sorov | None = None) -> Sorov:
    """Inkassatorning bir yoki bir nechta xabarini o'qiydi (ketma-ket chaqirsa bo'ladi)."""
    s = sorov or Sorov()
    for xom in matn.splitlines():
        line = re.sub(r"^[\s•·●▪►>*\-–—]+", "", xom).strip()   # «• W063 ... йук» -> «W063 ... йук»
        if not line:
            continue
        low = norm(line)
        if re.fullmatch(SANA_RE + r"\.?", line):
            s.sana = _sana(line)
            continue
        m = re.search(r"(\d+)\s*та\s*филиал", low)
        if m:
            s.spisok = int(m.group(1))
            continue
        m = re.search(r"(?:итого|жами)\D*(\d+)", low)
        if m:
            s.itogo = int(m.group(1))
            continue
        m = re.match(r"^(.+?)\s+(иук|иок|yoq|yuq|нет)[.!]?$", low)
        if m:
            nom = line[: len(line) - len(line.split()[-1])].strip()
            dm = re.match(r"^" + SANA_RE + r"\s+", nom)
            try:
                yd = _sana(dm.group(1)) if dm else None
            except ValueError:
                yd = None
            nom = nom[dm.end():] if dm else nom   # «14.12.26 Фестиваль йук» -> «Фестиваль» (sana alohida)
            s.yoq.append(nom)
            s.yoq_sana.append(yd)
            s.yoq_qator.append(xom.strip())
            continue
        # «Келес кушилади 1 500 000» -> «Келес 1 500 000 кушилади» (summa so'zdan keyin yozilgan bo'lsa)
        ks = re.match(r"^(.*?)\s+(кушилади|кушилсин|qoshiladi|qo'shiladi)[.!]?\s+(" + SUMMA_RE + r")\s*(so'm|сум|сўм)?$",
                      line, flags=re.I)
        if ks and len(re.sub(r"\D", "", ks.group(3))) >= 4:
            line = f"{ks.group(1)} {ks.group(3)} {ks.group(2)}"
            low = norm(line)
        m = re.match(SANA_RE + r"\s+(.+?)\s+(кушилади|кушилсин|qoshiladi|qo'shiladi)[.!]?$", line, flags=re.I) \
            or re.match(SANA_RE + r"\s+(.+?)\s+(кушилади|кушилсин)[.!]?$", low) \
            or re.match(r"^()(.+?)\s+(кушилади|кушилсин|qoshiladi|qo'shiladi)[.!]?$", line, flags=re.I) \
            or re.match(r"^()(.+?)\s+(кушилади|кушилсин)[.!]?$", low)   # sanasiz: «Келес кушилади» — shu kun
        if m:
            try:
                d = _sana(m.group(1)) if m.group(1) else None
            except ValueError:
                s.oqilmadi.append(xom.strip())
                continue
            rest = m.group(2).strip()
            sm = re.search(r"\s(" + SUMMA_RE + r")$", rest)
            summa = None
            if sm and len(re.sub(r"\D", "", sm.group(1))) >= 4:
                summa = int(re.sub(r"\D", "", sm.group(1)))
                if sm.group(1).lstrip()[0] in "-−–":
                    summa = -summa
                rest = rest[: sm.start()].strip()
            s.qoshish.append((d, rest, summa))
            s.qoshish_qator.append(xom.strip())
            continue
        # Hech biriga mos kelmadi: filial/sana/йук/кушилади bor bo'lsa — «o'qilmadi», salomlashish bo'lsa — e'tiborsiz
        if re.search(r"\bW\d+|иук|иок|кушил|qoshil|" + SANA_RE, low):
            s.oqilmadi.append(xom.strip())
        else:
            s.boshqa.append(xom.strip())
    return s


# ---------------------------------------------------------------- reportlar
def report_path(folder: Path, d: date) -> Path:
    return folder / f"report_{d:%d.%m.%Y}.xlsx"


def load_report(path: Path, vnesenie: list | None = None) -> list[list]:
    """«Отчет» qatorlari. «Смены»da «Внесения» bo'lsa, o'sha smenaning summasidan ayiriladi
    va (tochka, sana, vnesenie, eski, yangi) vnesenie ro'yxatiga yoziladi."""
    wb = openpyxl.load_workbook(path, data_only=True)
    rows = []
    for r in wb["Отчет"].iter_rows(min_row=2, values_only=True):
        if r[1]:
            rows.append([r[0], r[1], r[2], r[3], r[4] or 0])
    try:
        fayl_kuni = datetime.strptime(Path(path).stem[7:], "%d.%m.%Y").date()
    except ValueError:
        fayl_kuni = None
    if fayl_kuni in VNESENIE_YOQ:   # shu kun vnesenie ayirilmaydi
        return rows
    if "Смены" in wb.sheetnames:
        sm = list(wb["Смены"].iter_rows(values_only=True))
        if sm:
            h = [str(x or "").strip() for x in sm[0]]
            try:
                iT, iV, iB = h.index("Точка"), h.index("Внесения"), h.index("Выручка")
            except ValueError:
                return rows
            ishlatilgan: set[int] = set()
            for r in sm[1:]:
                if not r or not r[iT] or not r[iV]:
                    continue
                vn = int(round(float(r[iV] or 0)))
                if vn <= 0:
                    continue
                vyr = int(round(float(r[iB] or 0)))
                mos = [i for i, x in enumerate(rows) if x[1] == r[iT] and i not in ishlatilgan]
                aniq = [i for i in mos if int(round(float(rows[i][4]))) == vyr] or mos
                if not aniq:
                    continue
                i = aniq[0]
                ishlatilgan.add(i)
                eski = rows[i][4]
                rows[i][4] = eski - vn
                if vnesenie is not None:
                    vnesenie.append((rows[i][1], str(rows[i][0]), vn, eski, rows[i][4]))
    return rows


class Xato(Exception):
    pass


@dataclass
class Reja:
    """Tasdiqlashdan oldingi tahlil."""
    sana: date
    rows: list[list]                       # doimiy qoidalardan keyingi bugungi qatorlar
    filiallar: int                         # shu kundagi filiallar soni
    kechagi: date
    kechagidan: list[str]                  # kechagida bor, bugun yo'q -> faqat TAKLIF (o'zi qo'shmaydi)
    ochiriladi: list[str]                  # inkassator "йук" deganlari
    qoshiladi: list[list]                  # [sana, tochka, firma, schet, summa]
    ogohlantirish: list[str]
    firma: str = ""
    schet: str = ""
    doimiy_qoshilgan: list[list] = field(default_factory=list)   # reportda yo'q, biz 0 bilan qo'shganlar
    vnesenie: list[tuple] = field(default_factory=list)          # (tochka, sana, vnesenie, eski, yangi)
    yangi: list[str] = field(default_factory=list)               # bugun bor, kechagi reportda yo'q
    oqilmadi: list[tuple] = field(default_factory=list)          # (asl qator, sabab) — qayta yuborish kerak
    taxmin: list[str] = field(default_factory=list)              # «Центробанк» -> W212 S Центрбанк
    kech_tanlangan: list[str] = field(default_factory=list)      # inkassator «Qo'shamiz» desa -> 0 bilan
    kech_javob: bool | None = None                               # None — hali so'ralmadi/javob yo'q
    spisok: int | None = None                                    # inkassator aytgan filial soni
    faqat: bool = False                                          # «faqat ro'yxat» kuni

    def natija_soni(self, kechagini_qosh: bool = True) -> tuple[int, int, int]:
        """(filiallar, hujjatlar, summa) — tasdiqlansa nima chiqadi."""
        kech = [t for t in self.kech_tanlangan if t not in self.ochiriladi] if kechagini_qosh else []
        fil = filiallar_soni([r for r in self.rows if r[1] not in self.ochiriladi]) + len(kech)
        summa = sum(r[4] for r in self.rows if r[1] not in self.ochiriladi) + sum(r[4] for r in self.qoshiladi)
        return fil, fil + len(self.qoshiladi), summa


@dataclass
class Natija:
    fayl: Path
    filiallar: int
    hujjatlar: int
    summa: int
    ogohlantirish: list[str]
    izoh: list[str]
    qatorlar: list[tuple] = field(default_factory=list)   # (sana, tochka, summa, turi) — statistika uchun


def vnesenie_matni(v: tuple) -> str:
    """«16.12 W051 S Ардус — 10 417 000» (Qo'shildi qatorlari kabi)."""
    t, sana, vn, eski, yangi = v
    return f"{sana[:5]} {t} — {vn:,}".replace(",", " ")


def filiallar_soni(rows) -> int:
    return len({code(r[1]) for r in rows})


def mavjud_sanalar(reports: Path) -> list[date]:
    out = []
    for p in reports.glob("report_*.xlsx"):
        try:
            out.append(datetime.strptime(p.stem[7:], "%d.%m.%Y").date())
        except ValueError:
            pass
    return sorted(out, reverse=True)


def tayyorla(sorov: Sorov, reports: Path) -> Reja:
    if not sorov.sana:
        raise Xato("Sana tanlanmagan.")
    d = sorov.sana
    p = report_path(reports, d)
    if not p.exists():
        raise Xato(f"{p.name} hali yo'q (Safia Finance'dan kelmagan).")
    vn_bugun: list[tuple] = []
    bugun = load_report(p, vn_bugun)
    firma, schet = bugun[0][2], bugun[0][3]
    sana_s = f"{d:%d.%m.%Y}"
    ogoh: list[str] = []
    vnesenie: list[tuple] = []

    faqat = d in FAQAT_ROYXAT
    oqilmadi: list[tuple] = []
    taxmin: list[str] = []
    royxat_yoq: list[str] = []   # ro'yxatda bor, reportda yo'q -> so'raladi
    if faqat:
        # ro'yxatdagi filiallar + inkassator qo'shimcha yozgan filiallar
        bugun_nom = sorted({r[1] for r in bugun})
        tanlangan: list[str] = [t for t in bugun_nom if code(t) in FAQAT_FILIALLAR]
        for xom in sorov.boshqa + sorov.oqilmadi:
            nom = royxat_nomi(xom)
            if not nom or not re.search(r"[A-Za-zА-Яа-яЁёЎўҚқҒғҲҳ]", nom) \
                    or set(norm(nom).split()) <= {norm(x) for x in SALOM}:
                continue
            top = find_branch(nom, bugun_nom)
            if len(top) != 1:
                if not find_branch(nom, sorted(FAQAT_FILIALLAR.values())):
                    oqilmadi.append((xom, "reportda topilmadi" if not top else "aniq emas: " + ", ".join(top)))
            elif top[0] not in tanlangan:
                tanlangan.append(top[0])
                if not re.match(r"^\s*W\d+", nom) and norm(nom) != norm(name_part(top[0])):
                    taxmin.append(f"«{nom}» → {top[0]}")
        rows = [r for r in bugun if r[1] in tanlangan]
        bor_kod = {code(t) for t in tanlangan}
        doimiy = [[sana_s, nom, firma, schet, 0] for k, nom in DOIMIY_QOSHISH.items()
                  if k in FAQAT_FILIALLAR and k not in bor_kod]
        rows += doimiy
        royxat_yoq = [nom for k, nom in FAQAT_FILIALLAR.items()
                      if k not in bor_kod and k not in DOIMIY_QOSHISH]
    else:
        oqilmadi = [(q, "tushunilmadi") for q in sorov.oqilmadi]
        rows = [r for r in bugun if code(r[1]) not in DOIMIY_OLIB_TASHLASH]
        doimiy = [[sana_s, nom, firma, schet, 0] for k, nom in DOIMIY_QOSHISH.items()
                  if not any(code(r[1]) == k for r in rows)]
        rows += doimiy

    kechagi = d - timedelta(days=1)
    kp = report_path(reports, kechagi)
    kechagidan: list[str] = []
    yangi: list[str] = []
    yopiq = yopiq_kodlar(d)
    yopiq_nomlar: set[str] = set()          # kechagi reportda bor, hozir vaqtincha yopiq
    if faqat:
        kechagidan = royxat_yoq   # ro'yxat kuni: kechagi bilan emas, ro'yxat bilan solishtiriladi
    elif kp.exists():
        bor = {code(r[1]) for r in rows}
        kecha_kod = {code(r[1]) for r in load_report(kp)}
        yangi = sorted({r[1] for r in rows if code(r[1]) not in kecha_kod and code(r[1]) not in DOIMIY_QOSHISH})
        for t in sorted({r[1] for r in load_report(kp)}):
            if code(t) in yopiq:
                yopiq_nomlar.add(t)
            elif code(t) not in bor and code(t) not in DOIMIY_OLIB_TASHLASH:
                kechagidan.append(t)
                bor.add(code(t))
    else:
        ogoh.append(f"Kechagi report ({kp.name}) yo'q, solishtirib bo'lmadi.")

    hammasi = sorted({r[1] for r in rows} | set(kechagidan))
    ochir: list[str] = []

    def eslat(nom: str, t: str) -> None:
        bez_s = lambda x: norm(re.sub(r"^\s*[SsСс]\s+", "", x))
        if not re.match(r"^\s*W\d+", nom) and bez_s(nom) != bez_s(name_part(t)) \
                and bez_s(nom) != bez_s(re.sub(r"^\s*[SsСс]\s+mini\s+", "", name_part(t), flags=re.I)):
            taxmin.append(f"«{nom}» → {t}")

    kutilgan: list[tuple] = []   # asosiy qismda topilmagan «йук» — qo'shilganlardan qidiriladi
    for i, nom in enumerate(sorov.yoq):
        xom = sorov.yoq_qator[i] if i < len(sorov.yoq_qator) else f"{nom} йук"
        yd = sorov.yoq_sana[i] if i < len(sorov.yoq_sana) else None
        if yd and yd != d:
            kutilgan.append((nom, xom, yd))   # boshqa sana — faqat o'sha sanadagi qo'shilgan qator o'chadi
            continue
        top = find_branch(nom, hammasi) or find_branch(nom, sorted(yopiq_nomlar))
        if not top:
            kutilgan.append((nom, xom, yd))
            continue
        if len(top) != 1:
            oqilmadi.append((xom, "filial topilmadi" if not top else "aniq emas: " + ", ".join(top)))
        elif top[0] in yopiq_nomlar and top[0] not in {r[1] for r in rows}:
            pass   # vaqtincha yopiq va bugun reportda ham yo'q — «йук» ni jim qabul qilamiz
        elif top[0] not in ochir:
            ochir.append(top[0])
            eslat(nom, top[0])

    qosh: list[list] = []
    for i, (qd, nom, summa) in enumerate(sorov.qoshish):
        qd = qd or d   # sana yozilmagan bo'lsa — shu kun
        xom = sorov.qoshish_qator[i] if i < len(sorov.qoshish_qator) else f"{qd:%d.%m} {nom} кушилади"
        qp = report_path(reports, qd)
        vn_q: list[tuple] = []
        manba = load_report(qp, vn_q) if qp.exists() else []
        # O'sha kun reporti + bugungi report + kechagidan yo'q bo'lganlar (masalan «25.12 Келес кушилади»:
        # Келес bugungi reportda yo'q, kechagida bor edi — 0 bilan qo'shiladi va alohida so'ralmaydi)
        nom, summa = nom_raqam_tuzat(nom, summa, sorted({r[1] for r in manba} | {r[1] for r in bugun}))
        top = find_branch(nom, sorted({r[1] for r in manba} | {r[1] for r in bugun} | set(kechagidan)))
        if len(top) != 1:
            oqilmadi.append((xom, "filial topilmadi" if not top else "aniq emas: " + ", ".join(top)))
            continue
        t = top[0]
        eslat(nom, t)
        if summa is None:
            if not manba:
                oqilmadi.append((xom, f"{qd:%d.%m} reporti botda yo'q — summani yozib yuboring"))
                continue
            summa = sum(r[4] for r in manba if r[1] == t)
            vnesenie += [v for v in vn_q if v[0] == t]
        qosh.append([f"{qd:%d.%m.%Y}", t, firma, schet, summa])
        if t in kechagidan:
            kechagidan.remove(t)

    # «йук» qo'shilgan qatorga tegishli bo'lsa (masalan oldin «12.12 Сити Молл 1 кушилади» yozilgan) — o'chiramiz
    for nom, xom, yd in kutilgan:
        mos = lambda q: yd is None or q[0] == f"{yd:%d.%m.%Y}"
        top = find_branch(nom, sorted({q[1] for q in qosh if mos(q)}))
        if len(top) == 1:
            qosh = [q for q in qosh if not (q[1] == top[0] and mos(q))]
            belgi = f"{yd:%d.%m} {top[0]}" if yd else top[0]
            if belgi not in ochir:
                ochir.append(belgi)
            eslat(nom, top[0])
            continue
        if yd and yd != d:
            top2 = find_branch(nom, sorted({q[1] for q in qosh} | {r[1] for r in bugun}))
            oqilmadi.append((xom, f"{yd:%d.%m} sanasida bunday qo'shilgan qator yo'q" if top2 else "filial topilmadi"))
            continue
        elif faqat and not top and find_branch(nom, sorted({r[1] for r in bugun})):
            continue   # ro'yxatda yo'q filialga «йук» — baribir faylga tushmaydi
        else:
            oqilmadi.append((xom, "filial topilmadi" if not top else "aniq emas: " + ", ".join(top)))
    vnesenie = [v for v in vnesenie if v[0] not in ochir or v[0] in {r[1] for r in rows}]
    ichida = {r[1] for r in rows}
    vnesenie = [v for v in vn_bugun if v[0] not in ochir and v[0] in ichida] + vnesenie
    return Reja(d, rows, filiallar_soni(rows), kechagi, kechagidan, ochir, qosh, ogoh, firma, schet, doimiy,
                vnesenie, yangi, oqilmadi, taxmin, spisok=sorov.spisok, faqat=faqat)


def yakunla(reja: Reja, chiqish: Path, kechagini_qosh: bool = True) -> Natija:
    """Avval reportdagi filiallar A->Я saralanadi; biz qo'shganlar aralashmaydi, pastda turadi:
    doimiy (Сити Молл экс) -> kechagidan 0 bilan -> boshqa kunlardan qo'shilganlar."""
    sana_s = f"{reja.sana:%d.%m.%Y}"
    doimiy = {r[1] for r in reja.doimiy_qoshilgan}
    asosiy = [list(r) for r in reja.rows if r[1] not in doimiy and r[1] not in reja.ochiriladi]
    asosiy.sort(key=lambda r: r[1].lower())
    pastki = [list(r) for r in reja.doimiy_qoshilgan if r[1] not in reja.ochiriladi]
    izoh = []
    if kechagini_qosh:
        for t in reja.kech_tanlangan:
            if t not in reja.ochiriladi:
                pastki.append([sana_s, t, reja.firma, reja.schet, 0])
                izoh.append(f"Kechagidan 0 bilan qo'shildi: {t}")
    izoh += [f"O'chirildi: {t}" for t in reja.ochiriladi]
    izoh += [vnesenie_matni(v) for v in reja.vnesenie]
    izoh += [f"Qo'shildi: {r[0][:5]} {r[1]} — {r[4]:,}".replace(",", " ") for r in reja.qoshiladi]
    allr = asosiy + pastki + sorted((list(r) for r in reja.qoshiladi), key=_sana_kalit)
    fayl = chiqish / f"инкасса {reja.sana:%d,%m}.xlsx"
    _yoz(allr, fayl, asosiy_soni=len(asosiy))
    fil = filiallar_soni(asosiy + pastki)
    doimiy_n = len([r for r in reja.doimiy_qoshilgan if r[1] not in reja.ochiriladi])
    turlar = (["report"] * len(asosiy) + ["doimiy"] * doimiy_n + ["kechagidan"] * (len(pastki) - doimiy_n)
              + ["qoshilgan"] * len(reja.qoshiladi))
    qatorlar = [(str(r[0]), r[1], int(r[4] or 0), t) for r, t in zip(allr, turlar)]
    return Natija(fayl, fil, fil + len(reja.qoshiladi), sum(r[4] for r in allr), list(reja.ogohlantirish), izoh,
                  qatorlar)


def yig(sorov: Sorov, reports: Path, chiqish: Path) -> Natija:
    """Bir qadamda: kechagidan qo'shish faqat spisok soni kam bo'lsa (inkassator aytgan son bilan)."""
    reja = tayyorla(sorov, reports)
    qosh = bool(sorov.spisok and reja.filiallar < sorov.spisok)
    if qosh:
        reja.kech_tanlangan = list(reja.kechagidan)
    n = yakunla(reja, chiqish, kechagini_qosh=qosh)
    if sorov.spisok and reja.filiallar + (len(reja.kechagidan) if qosh else 0) != sorov.spisok:
        n.ogohlantirish.append(f"Spisokda {reja.filiallar} ta filial, inkassator {sorov.spisok} ta dedi.")
    if sorov.itogo and n.hujjatlar != sorov.itogo:
        n.ogohlantirish.append(f"Hujjatlar {n.hujjatlar} ta chiqdi, inkassator итого {sorov.itogo} dedi.")
    return n


# ---------------------------------------------------------------- tayyor faylni tuzatish
@dataclass
class Tuzatish:
    fayl: Path
    ochirildi: list[str]
    qoshildi: list[list]
    oqilmadi: list[tuple]
    hujjatlar: int
    summa: int


def fayl_qatorlari(path: Path) -> list[list]:
    """Tayyor «инкасса» faylidan [Дата, Точка, Фирма, Счет, Сумма] qatorlari (Итого gacha)."""
    ws = openpyxl.load_workbook(path, data_only=True).worksheets[0]
    satrlar = list(ws.iter_rows(values_only=True))
    bosh, ust = 0, {"Дата": 0, "Точка": 1, "Фирма": 2, "Счет": 3, "Сумма": 4}
    for i, r in enumerate(satrlar[:10]):
        h = [str(x or "").strip() for x in r]
        if "Точка" in h:
            bosh = i + 1
            ust = {k: h.index(k) if k in h else v for k, v in ust.items()}
            break
    rows = []
    for r in satrlar[bosh:]:
        t = r[ust["Точка"]] if len(r) > ust["Точка"] else None
        if not t or str(t).strip().lower() == "итого":
            if any(str(x or "").strip().lower() == "итого" for x in r):
                break
            continue
        g = lambda k: r[ust[k]] if len(r) > ust[k] else None
        sm = g("Сумма")
        try:
            sm = int(round(float(sm or 0)))
        except (TypeError, ValueError):
            sm = 0
        sana = g("Дата")
        if isinstance(sana, datetime):
            sana = f"{sana:%d.%m.%Y}"
        rows.append([sana, str(t).strip(), g("Фирма"), g("Счет"), sm])
    return rows


def faylni_tuzat(path: Path, sorov: Sorov, reports: Path, chiqish: Path) -> Tuzatish:
    """«Филиал йук» — o'sha filial qatorlari o'chadi; «DD.MM Филиал кушилади [summa]» — pastga qo'shiladi
    (summa yozilmasa — o'sha kun reportidan, smenalar birlashtirilib, vnesenie ayirilgan holda)."""
    rows = fayl_qatorlari(path)
    if not rows:
        raise Xato("Faylda filial qatorlari topilmadi.")
    nomlar = sorted({r[1] for r in rows})
    firma = next((r[2] for r in rows if r[2]), "")
    schet = next((r[3] for r in rows if r[3]), "")
    # fayl qaysi kunniki — eng ko'p uchragan sana
    from collections import Counter
    fayl_sana = None
    for v, _ in Counter(str(r[0]) for r in rows if r[0]).most_common(3):
        try:
            fayl_sana = _sana(v[:10])
            break
        except (ValueError, IndexError):
            continue
    ochir, oqilmadi, qosh = [], [], []
    def kuni(r):
        try:
            return _sana(str(r[0])[:10]) if not isinstance(r[0], date) else r[0]
        except (ValueError, IndexError):
            return None
    for i, nom in enumerate(sorov.yoq):
        xom = sorov.yoq_qator[i] if i < len(sorov.yoq_qator) else f"{nom} йук"
        yd = sorov.yoq_sana[i] if i < len(sorov.yoq_sana) else None
        # sana yozilgan bo'lsa — faqat o'sha sanadagi qator; yozilmasa — fayl kunidagi (bo'lmasa — hammasi)
        tanla = (lambda r, yd=yd: kuni(r) == yd) if yd else None
        top = find_branch(nom, sorted({r[1] for r in rows if (tanla is None or tanla(r))}))
        if len(top) != 1:
            sabab = (f"faylda {yd:%d.%m} sanasida topilmadi" if yd else "faylda topilmadi") if not top \
                else "aniq emas: " + ", ".join(top)
            oqilmadi.append((xom, sabab))
            continue
        t = top[0]
        if tanla is None:
            kun_q = [r for r in rows if r[1] == t and kuni(r) == fayl_sana]
            tanla = (lambda r: kuni(r) == fayl_sana) if kun_q else (lambda r: True)
        oldin = len(rows)
        rows = [r for r in rows if not (r[1] == t and tanla(r))]
        if len(rows) < oldin:
            ochir.append(f"{yd:%d.%m} {t}" if yd else t)
    for i, (qd, nom, summa) in enumerate(sorov.qoshish):
        qd = qd or fayl_sana
        xom = sorov.qoshish_qator[i] if i < len(sorov.qoshish_qator) else f"{nom} кушилади"
        if qd is None:
            oqilmadi.append((xom, "sanani yozing: DD.MM Филиал кушилади"))
            continue
        qp = report_path(reports, qd)
        manba = load_report(qp) if qp.exists() else []
        kp = report_path(reports, qd - timedelta(days=1))
        kecha = {r[1] for r in load_report(kp)} if kp.exists() else set()
        nom, summa = nom_raqam_tuzat(nom, summa, sorted({r[1] for r in manba} | set(nomlar)))
        top = find_branch(nom, sorted({r[1] for r in manba} | set(nomlar) | set(ochir))) \
            or find_branch(nom, sorted(kecha))   # kechagida bor, o'sha kuni yo'q — 0 bilan
        if len(top) != 1:
            oqilmadi.append((xom, "filial topilmadi" if not top else "aniq emas: " + ", ".join(top)))
            continue
        t = top[0]
        if summa is None:
            if manba and t not in {r[1] for r in manba} and t in kecha:
                summa = 0
            elif not manba:
                oqilmadi.append((xom, f"{qd:%d.%m} reporti botda yo'q — summani yozib yuboring"))
                continue
            summa = sum(r[4] for r in manba if r[1] == t)
        q = [f"{qd:%d.%m.%Y}", t, firma, schet, summa]
        rows.append(q)
        qosh.append(q)
    fayl = chiqish / path.name
    # qizil (dublikat) belgisi faqat asosiy qismga: boshidan fayl kuni bilan ketma-ket kelgan qatorlar
    asosiy = 0
    for r in rows:
        if fayl_sana and str(r[0])[:10] in (f"{fayl_sana:%d.%m.%Y}", f"{fayl_sana:%Y-%m-%d}"):
            asosiy += 1
        else:
            break
    rows = rows[:asosiy] + sorted(rows[asosiy:], key=_sana_kalit)   # pastki qism — sana bo'yicha
    _yoz(rows, fayl, asosiy_soni=asosiy or None)
    # hujjat soni: fayl kunidagi qatorlar — filial bo'yicha (smenalar bitta), boshqa kunlardan qo'shilganlar — har biri alohida
    kun = (f"{fayl_sana:%d.%m.%Y}", f"{fayl_sana:%Y-%m-%d}") if fayl_sana else ()
    asos = [r for r in rows if str(r[0])[:10] in kun] if kun else rows
    huj = filiallar_soni(asos) + (len(rows) - len(asos))
    return Tuzatish(fayl, ochir, qosh, oqilmadi, huj, sum(int(r[4] or 0) for r in rows))


def _sana_kalit(r) -> tuple:
    """Qo'shilgan qatorlarni tartiblash: sana (yangisi tepada), keyin filial nomi."""
    v = r[0]
    try:
        d = v.date() if isinstance(v, datetime) else v if isinstance(v, date) else _sana(str(v)[:10])
    except (ValueError, IndexError):
        d = date.min
    return (-d.toordinal(), str(r[1]).lower())


def _yoz(rows: list[list], fayl: Path, asosiy_soni: int | None = None) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Отчет"
    ws.append(["Дата", "Точка", "Фирма", "Счет", "Сумма"])
    for r in rows:
        ws.append(r)
    last = len(rows) + 1
    thin = Side(style="thin", color="BFBFBF")
    for row in ws.iter_rows(min_row=1, max_row=last, max_col=5):
        for c in row:
            c.border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center")
    acc = '_-* #,##0_-;\\-* #,##0_-;_-* "-"??_-;_-@_-'   # Excel'dagi "Финансовый" formati (sizning faylingizdagidek)
    for (c,) in ws.iter_rows(min_row=2, max_row=last, min_col=5, max_col=5):
        c.number_format = acc
    for (c,) in ws.iter_rows(min_row=2, max_row=last, min_col=4, max_col=4):
        c.number_format = "@"
    ws.auto_filter.ref = f"A1:E{last}"
    ws.conditional_formatting.add(
        f"B2:B{(asosiy_soni if asosiy_soni is not None else len(rows)) + 1}",
        Rule(type="duplicateValues", dxf=DifferentialStyle(
            font=Font(color="9C0006"), fill=PatternFill(bgColor="FFC7CE", fill_type="solid"))))
    ws.cell(row=last + 2, column=4, value="Итого").font = Font(bold=True)
    c = ws.cell(row=last + 2, column=5, value=f"=SUM(E2:E{last})")
    c.font = Font(bold=True)
    c.number_format = acc
    for k, w in zip("ABCDE", [11, 32, 27, 23, 15]):
        ws.column_dimensions[k].width = w
    ws.freeze_panes = "A2"
    fayl.parent.mkdir(parents=True, exist_ok=True)
    wb.save(fayl)

"""Inkassa ma'lumotlari Neon bazasida (Render diski vaqtinchalik, fayllar yo'qolib ketadi).

Jadvallar faqat inkassa_ bilan boshlanadi — Barsik jadvallariga tegilmaydi.
"""
from __future__ import annotations

import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import BigInteger, Date, DateTime, LargeBinary, String, Text, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from db import engine  # Barsik bilan bitta baza ulanishi


class Base(DeclarativeBase):
    pass


class Report(Base):
    __tablename__ = "inkassa_reports"
    sana: Mapped[date] = mapped_column(Date, primary_key=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class IUser(Base):
    __tablename__ = "inkassa_users"
    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ism: Mapped[str] = mapped_column(String(128), default="")
    tel: Mapped[str] = mapped_column(String(32), default="")
    username: Mapped[str] = mapped_column(String(64), default="")
    holat: Mapped[str] = mapped_column(String(16), default="")   # toldirmoqda, kutmoqda, ruxsat, rad


class Meta(Base):
    __tablename__ = "inkassa_meta"
    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[str] = mapped_column(String(256), default="")


class ISessiya(Base):
    """Inkassator ochiq sessiyasi — server qayta ishga tushsa (deploy, uxlab qolish) yo'qolmasligi uchun."""
    __tablename__ = "inkassa_sessiya"
    uid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    sana: Mapped[date] = mapped_column(Date)
    matn: Mapped[str] = mapped_column(Text, default="")
    kech: Mapped[str] = mapped_column(String(8), default="")     # "", "ha", "yoq"
    yomon: Mapped[str] = mapped_column(Text, default="")         # o'qilmagan qatorlar (qayta yuborilsa o'chadi)
    updated: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


SEP = "\n\u241e\n"   # xabarlar orasidagi ajratgich


def sessiya_saqla(uid: int, sana: date, matn: list[str], kech: bool | None, yomon=()) -> None:
    with Session(engine) as s, s.begin():
        r = s.get(ISessiya, uid) or ISessiya(uid=uid)
        r.sana, r.matn = sana, SEP.join(matn)
        r.kech = "" if kech is None else ("ha" if kech else "yoq")
        r.yomon = SEP.join(yomon)
        r.updated = datetime.now(timezone.utc)
        s.add(r)


def sessiya_ol(uid: int):
    """(sana, [xabarlar], kech_javob) yoki None. 2 kundan eski sessiya hisobga olinmaydi."""
    with Session(engine) as s:
        r = s.get(ISessiya, uid)
        if not r:
            return None
        upd = r.updated if r.updated.tzinfo else r.updated.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - upd > timedelta(days=2):
            return None
        kech = None if not r.kech else r.kech == "ha"
        return (r.sana, [x for x in r.matn.split(SEP) if x] if r.matn else [], kech,
                {x for x in (r.yomon or "").split(SEP) if x})


def sessiya_ochir(uid: int) -> None:
    with Session(engine) as s, s.begin():
        r = s.get(ISessiya, uid)
        if r:
            s.delete(r)


def init() -> None:
    Base.metadata.create_all(engine)


# ---------------------------------------------------------------- meta
def get_meta(key: str) -> str:
    with Session(engine) as s:
        m = s.get(Meta, key)
        return m.value if m else ""


def set_meta(key: str, value: str) -> None:
    with Session(engine) as s, s.begin():
        m = s.get(Meta, key) or Meta(key=key)
        m.value = value
        s.add(m)


def yopiq_yukla() -> dict:
    """Vaqtincha yopiq filiallarni (va vnesenie / faqat-ro'yxat kunlarini) bazadan yuklaydi."""
    vn_yukla()
    faqat_yukla()
    from . import logic
    v = get_meta("yopiq")
    if v:
        logic.VAQTINCHA_YOPIQ.clear()
        for qism in v.split(","):
            if ":" in qism:
                k, d = qism.split(":")
                logic.VAQTINCHA_YOPIQ[k] = date.fromisoformat(d)
    return logic.VAQTINCHA_YOPIQ


def vn_yukla() -> set:
    from . import logic
    v = get_meta("vn_yoq")
    if v:
        logic.VNESENIE_YOQ.clear()
        logic.VNESENIE_YOQ.update(date.fromisoformat(x) for x in v.split(",") if x and x != "-")
    return logic.VNESENIE_YOQ


def faqat_yukla() -> set:
    from . import logic
    v = get_meta("faqat")
    if v:
        logic.FAQAT_ROYXAT.clear()
        logic.FAQAT_ROYXAT.update(date.fromisoformat(x) for x in v.split(",") if x and x != "-")
    return logic.FAQAT_ROYXAT


def faqat_saqla(kunlar: set) -> None:
    set_meta("faqat", ",".join(sorted(d.isoformat() for d in kunlar)) or "-")


def vn_saqla(kunlar: set) -> None:
    set_meta("vn_yoq", ",".join(sorted(d.isoformat() for d in kunlar)) or "-")


def yopiq_saqla(royxat: dict) -> None:
    set_meta("yopiq", ",".join(f"{k}:{d.isoformat()}" for k, d in sorted(royxat.items())) or "-")


# ---------------------------------------------------------------- reportlar
def save_report(sana: date, data: bytes) -> None:
    with Session(engine) as s, s.begin():
        r = s.get(Report, sana) or Report(sana=sana)
        r.data = data
        r.created = datetime.now(timezone.utc)
        s.add(r)


def report_dates(limit: int = 5) -> list[date]:
    with Session(engine) as s:
        return list(s.scalars(select(Report.sana).order_by(Report.sana.desc()).limit(limit)))


def dump_reports(around: date, days: int = 10) -> Path:
    """Kerakli reportlarni vaqtinchalik papkaga yozadi (logic.py fayllar bilan ishlaydi)."""
    d = Path(tempfile.mkdtemp(prefix="inkassa_"))
    with Session(engine) as s:
        rows = s.scalars(select(Report).where(Report.sana >= around - timedelta(days=days),
                                              Report.sana <= around)).all()
        for r in rows:
            (d / f"report_{r.sana:%d.%m.%Y}.xlsx").write_bytes(r.data)
    return d


# ---------------------------------------------------------------- foydalanuvchilar
def get_user(uid: int) -> IUser | None:
    with Session(engine) as s:
        u = s.get(IUser, uid)
        if u:
            s.expunge(u)
        return u


def upsert_user(uid: int, **kw) -> IUser:
    with Session(engine) as s, s.begin():
        u = s.get(IUser, uid) or IUser(tg_id=uid)
        for k, v in kw.items():
            setattr(u, k, v)
        s.add(u)
        s.flush()
        s.expunge(u)
        return u


def users() -> list[IUser]:
    with Session(engine) as s:
        out = list(s.scalars(select(IUser).where(IUser.holat.in_(["kutmoqda", "ruxsat", "rad"]))))
        for u in out:
            s.expunge(u)
        return out


# ================================================================ statistika uchun tarix
from sqlalchemy import Integer, Text, delete  # noqa: E402


class Kun(Base):
    """Tasdiqlangan inkassatsiya (bitta fayl = bitta kun)."""
    __tablename__ = "inkassa_kun"
    sana: Mapped[date] = mapped_column(Date, primary_key=True)
    tasdiqlagan: Mapped[str] = mapped_column(String(128), default="")
    vaqt: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    filiallar: Mapped[int] = mapped_column(Integer, default=0)
    hujjatlar: Mapped[int] = mapped_column(Integer, default=0)
    jami: Mapped[int] = mapped_column(BigInteger, default=0)
    fayl_nomi: Mapped[str] = mapped_column(String(64), default="")
    fayl: Mapped[bytes] = mapped_column(LargeBinary, default=b"")


class Qator(Base):
    """Fayldagi har bir qator. turi: report | doimiy | kechagidan | qoshilgan."""
    __tablename__ = "inkassa_qator"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kun: Mapped[date] = mapped_column(Date, index=True)        # qaysi faylga kirgan
    sana: Mapped[date] = mapped_column(Date, index=True)       # qator sanasi (qaysi kunning puli)
    kod: Mapped[str] = mapped_column(String(16), index=True)
    tochka: Mapped[str] = mapped_column(String(128))
    summa: Mapped[int] = mapped_column(BigInteger, default=0)
    turi: Mapped[str] = mapped_column(String(16), default="report")


class Harakat(Base):
    """O'chirilgan filiallar va vneseniyalar. turi: ochirildi | vnesenie."""
    __tablename__ = "inkassa_harakat"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kun: Mapped[date] = mapped_column(Date, index=True)
    sana: Mapped[date] = mapped_column(Date)
    kod: Mapped[str] = mapped_column(String(16), index=True)
    tochka: Mapped[str] = mapped_column(String(128))
    turi: Mapped[str] = mapped_column(String(16))
    summa: Mapped[int] = mapped_column(BigInteger, default=0)
    izoh: Mapped[str] = mapped_column(Text, default="")


def _d(s: str) -> date:
    return datetime.strptime(str(s)[:10], "%d.%m.%Y").date()


def save_kun(reja, natija, tasdiqlagan: str) -> None:
    """Tasdiqlangan kunni (qayta tasdiqlansa — almashtirib) saqlaydi."""
    kun = reja.sana
    with Session(engine) as s, s.begin():
        for M in (Qator, Harakat):
            s.execute(delete(M).where(M.kun == kun))
        k = s.get(Kun, kun) or Kun(sana=kun)
        k.tasdiqlagan, k.vaqt = tasdiqlagan, datetime.now(timezone.utc)
        k.filiallar, k.hujjatlar, k.jami = natija.filiallar, natija.hujjatlar, int(natija.summa)
        k.fayl_nomi, k.fayl = natija.fayl.name, natija.fayl.read_bytes()
        s.add(k)
        for sana, tochka, summa, turi in natija.qatorlar:
            s.add(Qator(kun=kun, sana=_d(sana), kod=tochka.split()[0], tochka=tochka, summa=summa, turi=turi))
        bugun = {r[1]: r for r in reja.rows}
        for t in reja.ochiriladi:
            s.add(Harakat(kun=kun, sana=kun, kod=t.split()[0], tochka=t, turi="ochirildi",
                          summa=int(sum(r[4] for r in reja.rows if r[1] == t))))
        for t, sana, vn, eski, yangi in reja.vnesenie:
            s.add(Harakat(kun=kun, sana=_d(sana), kod=t.split()[0], tochka=t, turi="vnesenie", summa=vn,
                          izoh=f"{eski} -> {yangi}"))


def kunlar(boshi: date, oxiri: date) -> list[Kun]:
    with Session(engine) as s:
        out = list(s.scalars(select(Kun).where(Kun.sana >= boshi, Kun.sana <= oxiri).order_by(Kun.sana)))
        for k in out:
            s.expunge(k)
        return out


def qatorlar(boshi: date, oxiri: date) -> list[Qator]:
    """Shu oraliqdagi kunlarning puli (sana bo'yicha) — keyin qo'shilganlari ham."""
    with Session(engine) as s:
        out = list(s.scalars(select(Qator).where(Qator.sana >= boshi, Qator.sana <= oxiri)))
        for q in out:
            s.expunge(q)
        return out


def harakatlar(boshi: date, oxiri: date) -> list[Harakat]:
    with Session(engine) as s:
        out = list(s.scalars(select(Harakat).where(Harakat.kun >= boshi, Harakat.kun <= oxiri)
                             .order_by(Harakat.kun)))
        for h in out:
            s.expunge(h)
        return out


def kun_fayli(kun: date) -> tuple[str, bytes] | None:
    with Session(engine) as s:
        k = s.get(Kun, kun)
        return (k.fayl_nomi, k.fayl) if k and k.fayl else None

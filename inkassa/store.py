"""Inkassa ma'lumotlari Neon bazasida (Render diski vaqtinchalik, fayllar yo'qolib ketadi).

Jadvallar faqat inkassa_ bilan boshlanadi — Barsik jadvallariga tegilmaydi.
"""
from __future__ import annotations

import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import BigInteger, Date, DateTime, LargeBinary, String, select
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

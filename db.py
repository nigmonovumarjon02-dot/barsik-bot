import json
from datetime import datetime, timezone

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String, Text, create_engine, inspect, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from config import DATABASE_URL


def _url(u: str) -> str:
    if u.startswith("postgres://"):
        u = "postgresql://" + u[len("postgres://"):]
    if u.startswith("postgresql://"):
        u = "postgresql+psycopg://" + u[len("postgresql://"):]
    return u


engine = create_engine(_url(DATABASE_URL), pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), default="")          # Telegram'dagi ismi
    username: Mapped[str] = mapped_column(String(64), default="")
    full_name: Mapped[str] = mapped_column(String(128), default="")     # o'zi yozgan ism-familiya
    phone: Mapped[str] = mapped_column(String(32), default="")
    status: Mapped[str] = mapped_column(String(16), default="new")      # new, name, phone, pending, approved, rejected
    state: Mapped[str] = mapped_column(Text, default="{}")
    last_active: Mapped[str] = mapped_column(String(16), default="")   # 2026-12-9
    reminded: Mapped[str] = mapped_column(String(16), default="")
    remind: Mapped[bool] = mapped_column(Boolean, default=True)
    blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    ref: Mapped[int] = mapped_column(BigInteger, default=0)              # kim taklif qilgan


class Seen(Base):
    """Mini-ilova oxirgi marta qachon ochiq bo'lgani (onlayn status uchun)."""
    __tablename__ = "seen"
    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ts: Mapped[int] = mapped_column(BigInteger, default=0)       # unix vaqt
    off: Mapped[bool] = mapped_column(Boolean, default=False)    # ilova yopilgan


class Word(Base):
    """Admin qo'shgan so'zlar (asosiy 345 tadan tashqari)."""
    __tablename__ = "words"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ru: Mapped[str] = mapped_column(String(200))
    uz: Mapped[str] = mapped_column(String(200))
    g: Mapped[str] = mapped_column(String(60), default="")
    e1: Mapped[str] = mapped_column(String(300), default="")
    t1: Mapped[str] = mapped_column(String(300), default="")
    e2: Mapped[str] = mapped_column(String(300), default="")
    t2: Mapped[str] = mapped_column(String(300), default="")
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    def as_dict(self) -> dict:
        e = [[x, t] for x, t in ((self.e1, self.t1), (self.e2, self.t2)) if x]
        return {"id": self.id, "ru": self.ru, "uz": self.uz, "g": self.g, "e": e or [[self.ru, ""]]}


class Voice(Base):
    """Foydalanuvchi yuborgan ovozli javoblar (audio Telegram'da, bu yerda faqat file_id)."""
    __tablename__ = "voices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, index=True)
    day: Mapped[str] = mapped_column(String(16))
    topic: Mapped[str] = mapped_column(String(300), default="")
    dur: Mapped[int] = mapped_column(Integer, default=0)
    file_id: Mapped[str] = mapped_column(String(300))
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def init_db() -> None:
    Base.metadata.create_all(engine)
    # eski jadvalga yangi ustunlarni qo'shish (oddiy migratsiya)
    cols = {c["name"] for c in inspect(engine).get_columns("users")}
    if "ref" not in cols:
        with engine.begin() as c:
            c.execute(text("ALTER TABLE users ADD COLUMN ref BIGINT DEFAULT 0"))


def get_or_create(s: Session, tg_id: int, name: str = "") -> User:
    u = s.get(User, tg_id)
    if u is None:
        u = User(tg_id=tg_id, name=name[:128])
        s.add(u)
        s.flush()
    elif name and u.name != name[:128]:
        u.name = name[:128]
    if u.blocked:
        u.blocked = False
    return u


def load_state(u: User) -> dict:
    try:
        v = json.loads(u.state or "{}")
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


def users_to_remind(s: Session, today: str) -> list[User]:
    q = select(User).where(User.status == "approved", User.remind.is_(True), User.blocked.is_(False),
                           User.last_active != today, User.reminded != today)
    return list(s.scalars(q))


def pending(s: Session) -> list[User]:
    return list(s.scalars(select(User).where(User.status == "pending").order_by(User.created)))

import json
from datetime import datetime, timezone

from sqlalchemy import BigInteger, Boolean, DateTime, String, Text, create_engine, select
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


def init_db() -> None:
    Base.metadata.create_all(engine)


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

"""Database models. Works with PostgreSQL (Supabase) in production and SQLite locally."""
import os
import datetime as dt
from typing import Optional

from sqlalchemy import (Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        create_engine, delete, event)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool

DB_URL = os.getenv("DATABASE_URL", "sqlite:///./wayhome.db")
if DB_URL.startswith("postgres://"):
    DB_URL = "postgresql://" + DB_URL[len("postgres://"):]
if DB_URL.startswith("postgresql://"):
    DB_URL = "postgresql+psycopg://" + DB_URL[len("postgresql://"):]

if DB_URL.startswith("sqlite"):
    engine = create_engine(DB_URL, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _sqlite_fk(conn, _rec):  # SQLite ignores ON DELETE CASCADE unless this is on
        conn.execute("PRAGMA foreign_keys=ON")
elif os.getenv("VERCEL"):
    # Serverless: don't keep connections between requests; Supabase's pooler (port 6543) does the pooling.
    # prepare_threshold=None keeps it compatible with the pooler.
    engine = create_engine(DB_URL, poolclass=NullPool, connect_args={"prepare_threshold": None})
else:
    engine = create_engine(DB_URL, pool_pre_ping=True, pool_recycle=300, pool_size=5, max_overflow=5,
                           connect_args={"prepare_threshold": None})

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)  # stored as naive UTC


class Base(DeclarativeBase):
    pass


class Family(Base):
    __tablename__ = "families"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(150), unique=True, index=True)
    pw_hash: Mapped[str] = mapped_column(String(200))
    code: Mapped[str] = mapped_column(String(12), unique=True, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)


class Place(Base):
    __tablename__ = "places"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    kind: Mapped[str] = mapped_column(String(10), default="other")  # home | school | other
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    radius: Mapped[int] = mapped_column(Integer, default=150)


class Child(Base):
    __tablename__ = "children"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    color: Mapped[str] = mapped_column(String(10), default="#ea580c")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)
    # latest known state
    last_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    last_lon: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    last_acc: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    last_battery: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_fix_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, nullable=True)
    last_seen: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, nullable=True)
    at_place_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    at_place_since: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, nullable=True)
    trip_from_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    trip_dest_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    trip_started_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, nullable=True)


class Ping(Base):
    __tablename__ = "pings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    child_id: Mapped[int] = mapped_column(ForeignKey("children.id", ondelete="CASCADE"))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    acc: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    battery: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime)
    __table_args__ = (Index("ix_pings_child_time", "child_id", "recorded_at"),)


class Trip(Base):
    """A completed journey between two places. Used to learn typical travel times."""
    __tablename__ = "trips"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    child_id: Mapped[int] = mapped_column(ForeignKey("children.id", ondelete="CASCADE"), index=True)
    from_id: Mapped[int] = mapped_column(Integer)
    to_id: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[dt.datetime] = mapped_column(DateTime)
    ended_at: Mapped[dt.datetime] = mapped_column(DateTime)
    duration_s: Mapped[int] = mapped_column(Integer)
    distance_m: Mapped[float] = mapped_column(Float)


class Event(Base):
    """Arrived at / left a place: used for the dashboard timeline."""
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    child_id: Mapped[int] = mapped_column(ForeignKey("children.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # arrive | leave
    place_name: Mapped[str] = mapped_column(String(60))
    at: Mapped[dt.datetime] = mapped_column(DateTime)


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), index=True)
    child_id: Mapped[Optional[int]] = mapped_column(ForeignKey("children.id", ondelete="CASCADE"), nullable=True, index=True)  # NULL = to all children
    sender: Mapped[str] = mapped_column(String(10))  # parent | child
    kind: Mapped[str] = mapped_column(String(10), default="text")  # text | quick | sos
    text: Mapped[str] = mapped_column(Text)
    lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    lon: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)
    read_by_parent: Mapped[bool] = mapped_column(Boolean, default=False)
    acked: Mapped[bool] = mapped_column(Boolean, default=False)  # SOS acknowledged by parent


class LocateRequest(Base):
    """Parent pressed Refresh: phones should send a fresh location quickly until this time."""
    __tablename__ = "locate_requests"
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), primary_key=True)
    until: Mapped[dt.datetime] = mapped_column(DateTime)


def init_db():
    Base.metadata.create_all(engine)


def delete_child_data(db, child_id: int):
    """Remove a child and everything recorded about them (privacy: nothing is left behind)."""
    for model in (Ping, Trip, Event, Message):
        db.execute(delete(model).where(model.child_id == child_id))
    db.execute(delete(Child).where(Child.id == child_id))

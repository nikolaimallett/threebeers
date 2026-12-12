"""SQLAlchemy models. design.md §4 is the contract; keep these in sync."""

from sqlalchemy import (
    CheckConstraint,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    text,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
)

_naming_convention = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=_naming_convention)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String, unique=True)
    password_hash: Mapped[str] = mapped_column(String)
    display_name: Mapped[str | None] = mapped_column(String)
    is_admin: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_at: Mapped[str] = mapped_column(String)

    sessions: Mapped[list["Session"]] = relationship(back_populates="user")


class Session(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[str] = mapped_column(String)
    expires_at: Mapped[str] = mapped_column(String)

    user: Mapped["User"] = relationship(back_populates="sessions")


class Producer(Base):
    __tablename__ = "producers"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    name_norm: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    location: Mapped[str | None] = mapped_column(String)
    notes: Mapped[str | None] = mapped_column(String)
    # No FK on purpose: catalog rows survive account deletion; the id
    # dangles and renders as a "deleted user" (design.md §4/§5).
    created_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String)
    merged_into: Mapped[str | None] = mapped_column(ForeignKey("producers.id"))

    drinks: Mapped[list["Drink"]] = relationship(back_populates="producer")


class Drink(Base):
    __tablename__ = "drinks"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    name_norm: Mapped[str] = mapped_column(String)
    producer_id: Mapped[str] = mapped_column(ForeignKey("producers.id"), index=True)
    category: Mapped[str] = mapped_column(String)
    style: Mapped[str | None] = mapped_column(String)
    abv: Mapped[float | None] = mapped_column(Float)
    vintage: Mapped[int | None] = mapped_column(Integer)
    details: Mapped[str | None] = mapped_column(String)
    notes: Mapped[str | None] = mapped_column(String)
    # No FK on purpose — see Producer.created_by.
    created_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String)
    merged_into: Mapped[str | None] = mapped_column(ForeignKey("drinks.id"))
    active: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))

    producer: Mapped["Producer"] = relationship(back_populates="drinks")
    checkins: Mapped[list["Checkin"]] = relationship(back_populates="drink")


class Checkin(Base):
    __tablename__ = "checkins"
    __table_args__ = (CheckConstraint("rating BETWEEN 0 AND 10", name="ck_checkins_rating"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    # No FK on purpose — see Producer.created_by.
    user_id: Mapped[str] = mapped_column(String, index=True)
    drink_id: Mapped[str] = mapped_column(ForeignKey("drinks.id"), index=True)
    rating: Mapped[int | None] = mapped_column(Integer)  # 2x the displayed rating
    note: Mapped[str | None] = mapped_column(String)
    venue: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String)  # when the user drank it
    logged_at: Mapped[str] = mapped_column(String)  # when the row was created
    deleted: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))

    drink: Mapped["Drink"] = relationship(back_populates="checkins")
    photos: Mapped[list["Photo"]] = relationship(back_populates="checkin")


class Photo(Base):
    __tablename__ = "photos"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    checkin_id: Mapped[str] = mapped_column(ForeignKey("checkins.id"), index=True)
    path: Mapped[str] = mapped_column(String)
    thumb_path: Mapped[str] = mapped_column(String)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(String)

    checkin: Mapped["Checkin"] = relationship(back_populates="photos")

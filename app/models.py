"""SQLAlchemy models. design.md §4 is the contract; keep these in sync."""

from sqlalchemy import (
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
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

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    username: Mapped[str] = mapped_column(Text, unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str | None] = mapped_column(Text)
    is_admin: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_at: Mapped[str] = mapped_column(Text)

    sessions: Mapped[list["Session"]] = relationship(back_populates="user")


class Session(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[str] = mapped_column(Text)

    user: Mapped["User"] = relationship(back_populates="sessions")


class Producer(Base):
    __tablename__ = "producers"

    # The dedupe intent (one live producer per normalized name) carries a
    # matching partial unique index — merged rows stay out of it, so merging
    # stays possible (design.md §4; migration 0008).
    __table_args__ = (
        Index(
            "uq_producers_name_norm",
            "name_norm",
            unique=True,
            sqlite_where=text("merged_into IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    name_norm: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    # No FK on purpose: catalog rows survive account deletion; the id
    # dangles and renders as a "deleted user" (design.md §4/§5).
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    # Stamped on create (= created_at) and bumped on every edit; the snapshot
    # watermark and the /api/changes delta read it to see edits (design.md §4).
    updated_at: Mapped[str | None] = mapped_column(Text)
    merged_into: Mapped[str | None] = mapped_column(ForeignKey("producers.id"))

    drinks: Mapped[list["Drink"]] = relationship(back_populates="producer")


class Drink(Base):
    __tablename__ = "drinks"

    # The dedupe intent (one active drink per (producer, name_norm)) carries a
    # matching partial unique index — merged and inactive rows stay out of it,
    # so merging stays possible (design.md §4; migration 0008).
    __table_args__ = (
        Index(
            "uq_drinks_producer_name",
            "producer_id",
            "name_norm",
            unique=True,
            sqlite_where=text("active = 1"),
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    name_norm: Mapped[str] = mapped_column(Text)
    producer_id: Mapped[str] = mapped_column(ForeignKey("producers.id"), index=True)
    category: Mapped[str] = mapped_column(Text)
    style: Mapped[str | None] = mapped_column(Text)
    abv: Mapped[float | None] = mapped_column(Float)
    vintage: Mapped[int | None] = mapped_column(Integer)
    details: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    # No FK on purpose — see Producer.created_by.
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    # Stamped on create (= created_at) and bumped on every edit; the snapshot
    # watermark and the /api/changes delta read it to see edits (design.md §4).
    updated_at: Mapped[str | None] = mapped_column(Text)
    merged_into: Mapped[str | None] = mapped_column(ForeignKey("drinks.id"))
    active: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))

    producer: Mapped["Producer"] = relationship(back_populates="drinks")
    checkins: Mapped[list["Checkin"]] = relationship(back_populates="drink")
    tags: Mapped[list["Tag"]] = relationship(secondary="drink_tags")


class Tag(Base):
    __tablename__ = "tags"

    # The dedupe intent (one tag per normalized name) carries a matching
    # unique index (design.md §4; migration 0008).
    __table_args__ = (Index("uq_tags_name_norm", "name_norm", unique=True),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    name_norm: Mapped[str] = mapped_column(Text)
    # No FK on purpose — see Producer.created_by.
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)


# The drink <-> tag join: many-to-many, tags attach to drinks only
# (design.md §4). The composite primary key is the pair.
drink_tags = Table(
    "drink_tags",
    Base.metadata,
    Column("drink_id", ForeignKey("drinks.id"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id"), primary_key=True),
)


class Checkin(Base):
    __tablename__ = "checkins"
    __table_args__ = (CheckConstraint("rating BETWEEN 0 AND 10", name="ck_checkins_rating"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    # No FK on purpose — see Producer.created_by.
    user_id: Mapped[str] = mapped_column(Text, index=True)
    drink_id: Mapped[str] = mapped_column(ForeignKey("drinks.id"), index=True)
    rating: Mapped[int | None] = mapped_column(Integer)  # 2x the displayed rating
    note: Mapped[str | None] = mapped_column(Text)
    venue: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)  # when the user drank it
    logged_at: Mapped[str] = mapped_column(Text)  # when the row was created
    deleted: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))

    drink: Mapped["Drink"] = relationship(back_populates="checkins")

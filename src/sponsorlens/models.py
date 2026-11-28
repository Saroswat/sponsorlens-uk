"""Database schema.

A licence row is stored once and carries the snapshot that first included it and (once it
disappears from the register) the snapshot that removed it. Active licences have
removed_snapshot_id IS NULL. See SPEC.md Decisions #7-#8.
"""

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Snapshot(Base):
    __tablename__ = "snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    register_date: Mapped[date] = mapped_column(Date, index=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source_url: Mapped[str] = mapped_column(String(1000))
    # Not unique: the register could revert to an earlier day's exact file.
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    row_count: Mapped[int] = mapped_column(Integer)  # raw CSV data rows
    licence_count: Mapped[int] = mapped_column(Integer)  # distinct licences after de-duplication
    added_count: Mapped[int] = mapped_column(Integer)
    removed_count: Mapped[int] = mapped_column(Integer)
    # The first snapshot "adds" every licence; it is not a real change and is hidden from diffs.
    is_baseline: Mapped[bool] = mapped_column(Boolean, default=False)


class Licence(Base):
    __tablename__ = "licences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(40))
    organisation_name: Mapped[str] = mapped_column(String(500))
    legal_name: Mapped[str] = mapped_column(String(500))
    trading_name: Mapped[str | None] = mapped_column(String(500))
    name_norm: Mapped[str] = mapped_column(String(500))
    trading_name_norm: Mapped[str | None] = mapped_column(String(500))
    town: Mapped[str] = mapped_column(String(200))
    county: Mapped[str | None] = mapped_column(String(200))
    type_rating: Mapped[str] = mapped_column(String(200))
    worker_type: Mapped[str | None] = mapped_column(String(50))
    rating: Mapped[str] = mapped_column(String(200))
    route: Mapped[str] = mapped_column(String(200))
    first_seen_snapshot_id: Mapped[int] = mapped_column(ForeignKey("snapshots.id"), index=True)
    removed_snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("snapshots.id"), index=True)

    __table_args__ = (
        Index("ix_licences_key", "key"),
        # At most one *active* row per licence key.
        Index(
            "uq_licences_active_key",
            "key",
            unique=True,
            sqlite_where=text("removed_snapshot_id IS NULL"),
            postgresql_where=text("removed_snapshot_id IS NULL"),
        ),
    )


class ApiCache(Base):
    """Cached external API responses (e.g. Companies House), shared across processes."""

    __tablename__ = "api_cache"

    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    status: Mapped[int] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[float] = mapped_column(Float)  # unix seconds
    expires_at: Mapped[float] = mapped_column(Float, index=True)


class ReferenceSnapshot(Base):
    """A dated copy of a reference dataset (SOC coding index, Appendix Skilled Occupations...)."""

    __tablename__ = "reference_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dataset: Mapped[str] = mapped_column(String(50), index=True)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source_url: Mapped[str] = mapped_column(String(1000))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    published: Mapped[str | None] = mapped_column(String(100))  # version label / public_updated_at
    row_count: Mapped[int] = mapped_column(Integer)
    meta_json: Mapped[str | None] = mapped_column(Text)  # dataset-specific facts, e.g. thresholds


class SocIndexEntry(Base):
    """One row of the ONS SOC 2020 Volume 2 coding index."""

    __tablename__ = "soc_index_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("reference_snapshots.id"), index=True)
    unique_id: Mapped[str] = mapped_column(String(20))
    soc_code: Mapped[str] = mapped_column(String(4), index=True)
    soc_ext_code: Mapped[str | None] = mapped_column(String(10))
    title: Mapped[str] = mapped_column(String(300))  # natural word order
    index_title: Mapped[str] = mapped_column(String(300))  # INDEXOCC, reverse word order
    add_qualifier: Mapped[str | None] = mapped_column(String(300))
    ind_qualifier: Mapped[str | None] = mapped_column(String(300))
    default_flag: Mapped[str | None] = mapped_column(String(5))
    see_note: Mapped[str | None] = mapped_column(String(300))
    unit_group_title: Mapped[str] = mapped_column(String(300))
    search_text: Mapped[str] = mapped_column(String(800))
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary)


class OccupationRule(Base):
    """One row of a table in Immigration Rules Appendix Skilled Occupations."""

    __tablename__ = "occupation_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("reference_snapshots.id"), index=True)
    table_id: Mapped[str] = mapped_column(String(5), index=True)  # "1", "1a", "2", "2aa", ...
    soc_code: Mapped[str] = mapped_column(String(4), index=True)
    occupation_title: Mapped[str] = mapped_column(String(300))
    example_titles: Mapped[str | None] = mapped_column(Text)
    going_rate: Mapped[int | None] = mapped_column(Integer)  # annual GBP, 37.5h week
    going_rate_hourly: Mapped[float | None] = mapped_column(Float)
    rate_90: Mapped[int | None] = mapped_column(Integer)
    rate_80: Mapped[int | None] = mapped_column(Integer)
    rate_70: Mapped[int | None] = mapped_column(Integer)
    going_rate_text: Mapped[str | None] = mapped_column(
        Text
    )  # e.g. "See relevant pay band in Table 4"
    phd_points: Mapped[bool | None] = mapped_column(Boolean)

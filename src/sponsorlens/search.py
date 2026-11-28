"""Fuzzy candidate retrieval over the active register (the `search_register` agent tool).

Rows are grouped by organisation name. Each group exposes its legal name and, where the
register gives one, its trading name ("X Ltd T/A Y") as search aliases. Scoring is rapidfuzz
WRatio on normalised names, with a small bonus when the advert's town matches one of the
group's locations. See SPEC.md Decisions #11.
"""

from dataclasses import dataclass, field
from datetime import date
from threading import Lock
from typing import Literal

from pydantic import BaseModel
from rapidfuzz import fuzz, process
from sqlalchemy import select
from sqlalchemy.orm import Session

from sponsorlens.models import Licence
from sponsorlens.normalise import normalise_name, normalise_town, split_trading_name
from sponsorlens.register.ingest import latest_snapshot

TOWN_BONUS = 5.0
SCORE_CUTOFF = 50.0


class Location(BaseModel):
    town: str
    county: str | None = None


class RegisterCandidate(BaseModel):
    organisation_name: str
    legal_name: str
    trading_name: str | None
    score: float  # 0-100, name score plus town bonus, capped at 100
    name_score: float  # 0-100, name similarity only
    matched_on: Literal["legal_name", "trading_name"]
    town_match: bool | None  # None when no town was given
    locations: list[Location]
    routes: list[str]
    type_ratings: list[str]


class RegisterSearchResult(BaseModel):
    query: str
    query_normalised: str
    town: str | None
    snapshot_id: int | None
    register_date: date | None
    candidates: list[RegisterCandidate]


@dataclass
class _Group:
    organisation_name: str
    legal_name: str
    trading_name: str | None
    locations: dict[tuple[str, str], Location] = field(default_factory=dict)
    location_norms: set[tuple[str, str]] = field(default_factory=set)
    routes: set[str] = field(default_factory=set)
    type_ratings: set[str] = field(default_factory=set)


@dataclass
class RegisterIndex:
    snapshot_id: int | None
    register_date: date | None
    groups: list[_Group]
    aliases: list[str]
    alias_group: list[int]
    alias_kind: list[Literal["legal_name", "trading_name"]]
    exact: dict[str, list[int]]  # alias -> alias positions


def build_index(session: Session) -> RegisterIndex:
    snap = latest_snapshot(session)
    rows = session.execute(
        select(
            Licence.organisation_name,
            Licence.legal_name,
            Licence.trading_name,
            Licence.name_norm,
            Licence.trading_name_norm,
            Licence.town,
            Licence.county,
            Licence.route,
            Licence.type_rating,
        ).where(Licence.removed_snapshot_id.is_(None))
    ).all()

    by_name: dict[str, int] = {}
    groups: list[_Group] = []
    aliases: list[str] = []
    alias_group: list[int] = []
    alias_kind: list[Literal["legal_name", "trading_name"]] = []
    exact: dict[str, list[int]] = {}

    def add_alias(text: str, gi: int, kind: Literal["legal_name", "trading_name"]) -> None:
        exact.setdefault(text, []).append(len(aliases))
        aliases.append(text)
        alias_group.append(gi)
        alias_kind.append(kind)

    for org, legal, trading, name_norm, trading_norm, town, county, route, type_rating in rows:
        gkey = org.casefold()
        gi = by_name.get(gkey)
        if gi is None:
            gi = len(groups)
            by_name[gkey] = gi
            groups.append(_Group(organisation_name=org, legal_name=legal, trading_name=trading))
            add_alias(name_norm, gi, "legal_name")
            if trading_norm and trading_norm != name_norm:
                add_alias(trading_norm, gi, "trading_name")
        g = groups[gi]
        loc_key = (town.casefold(), (county or "").casefold())
        if loc_key not in g.locations:
            g.locations[loc_key] = Location(town=town, county=county)
            g.location_norms.add((normalise_town(town), normalise_town(county)))
        g.routes.add(route)
        g.type_ratings.add(type_rating)

    return RegisterIndex(
        snapshot_id=snap.id if snap else None,
        register_date=snap.register_date if snap else None,
        groups=groups,
        aliases=aliases,
        alias_group=alias_group,
        alias_kind=alias_kind,
        exact=exact,
    )


_cache: dict[str, RegisterIndex] = {}
_cache_lock = Lock()


def clear_index_cache() -> None:
    with _cache_lock:
        _cache.clear()


def get_index(session: Session) -> RegisterIndex:
    """Cached per database and snapshot; rebuilt automatically after a new ingest."""
    snap = latest_snapshot(session)
    snap_id = snap.id if snap else None
    db_key = str(session.get_bind().url)
    with _cache_lock:
        cached = _cache.get(db_key)
        if cached is not None and cached.snapshot_id == snap_id:
            return cached
    index = build_index(session)
    with _cache_lock:
        _cache[db_key] = index
    return index


def _contains_words(haystack: str, needle: str) -> bool:
    return f" {needle} " in f" {haystack} "


def _town_matches(query_town: str, location_norms: set[tuple[str, str]]) -> bool:
    for town, county in location_norms:
        for place in (town, county):
            if not place:
                continue
            if (
                place == query_town
                or _contains_words(query_town, place)
                or _contains_words(place, query_town)
                or fuzz.ratio(place, query_town) >= 90
            ):
                return True
    return False


def search_register(
    session: Session, name: str, town: str | None = None, limit: int = 10
) -> RegisterSearchResult:
    """Return up to `limit` register candidates for an employer name, best first."""
    index = get_index(session)
    legal_q, trading_q = split_trading_name(name)
    queries = [q for q in {normalise_name(legal_q), normalise_name(trading_q or "")} if q]
    query_normalised = normalise_name(name)
    result = RegisterSearchResult(
        query=name,
        query_normalised=query_normalised,
        town=town,
        snapshot_id=index.snapshot_id,
        register_date=index.register_date,
        candidates=[],
    )
    if not queries or not index.aliases:
        return result

    # best (name_score, closeness, alias position) per group
    best: dict[int, tuple[float, float, int]] = {}
    fetch = max(limit * 5, 50)
    for q in queries:
        hits = [(pos, 100.0) for pos in index.exact.get(q, [])]
        hits += [
            (pos, float(score))
            for _alias, score, pos in process.extract(
                q, index.aliases, scorer=fuzz.WRatio, limit=fetch, score_cutoff=SCORE_CUTOFF
            )
        ]
        for pos, score in hits:
            gi = index.alias_group[pos]
            closeness = fuzz.ratio(q, index.aliases[pos])
            current = best.get(gi)
            if current is None or (score, closeness) > current[:2]:
                best[gi] = (score, closeness, pos)

    town_n = normalise_town(town) if town else ""
    scored = []
    for gi, (name_score, closeness, pos) in best.items():
        g = index.groups[gi]
        town_match = _town_matches(town_n, g.location_norms) if town_n else None
        score = min(100.0, name_score + (TOWN_BONUS if town_match else 0.0))
        scored.append((score, bool(town_match), name_score, closeness, g, pos, town_match))

    scored.sort(key=lambda t: (-t[0], not t[1], -t[2], -t[3], t[4].organisation_name.casefold()))
    for score, _tm, name_score, _closeness, g, pos, town_match in scored[:limit]:
        result.candidates.append(
            RegisterCandidate(
                organisation_name=g.organisation_name,
                legal_name=g.legal_name,
                trading_name=g.trading_name,
                score=round(score, 1),
                name_score=round(name_score, 1),
                matched_on=index.alias_kind[pos],
                town_match=town_match,
                locations=sorted(g.locations.values(), key=lambda loc: (loc.town.casefold(), loc.county or "")),
                routes=sorted(g.routes),
                type_ratings=sorted(g.type_ratings),
            )
        )
    return result

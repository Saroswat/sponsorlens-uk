"""Fuzzy-only baseline: regex extraction + search_register + fixed score rules. No LLM.

This is the "what could you do without an agent" reference point for evals/report.md.
"""

import re
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from sponsorlens.search import search_register

LICENSED_MIN = 95.0
LIKELY_MIN = 85.0

_NAME = r"[A-Z0-9][\w&'’.+\-]*(?:\s+(?:[A-Z0-9&+][\w&'’.+\-]*|of|and|the|de|la))*"
_RECRUITER = re.compile(
    r"\b(our client|on behalf of (?:our|a) client|recruiting on behalf of our client|"
    r"via [A-Z][\w ]+ (?:recruitment|search|talent))",
    re.IGNORECASE,
)
_ON_BEHALF = re.compile(rf"\b(?:on behalf of|for)\s+(?!our client|a client)({_NAME})")
_EXPLICIT_CLIENT = re.compile(rf"\bon behalf of\s+(?!our client|a client|an? )({_NAME})")
_EXCLUDES = re.compile(
    r"(unable to|cannot|can't|can not|not able to)\s+(offer|provide)?\s*(visa\s+)?sponsor|"
    r"sponsorship\s+(is\s+)?not\s+(available|offered|provided|possible)|"
    r"not\s+eligible\s+for\s+(visa\s+)?sponsorship|\bno\s+(visa\s+)?sponsorship|"
    r"do(es)?\s+not\s+(offer|provide)\s+(visa\s+)?sponsorship|cannot\s+sponsor",
    re.IGNORECASE,
)
_PATTERNS = [
    re.compile(
        rf"^\s*[^\n]*?\s[-–]\s+({_NAME})\s*(?:,|\.|\bis\b|\bin\b)"
    ),  # "Title - Company, Town"
    re.compile(rf"\bat\s+({_NAME})\s*(?:,|\.|\bin\b|$)"),  # "Title at Company, Town"
    re.compile(
        rf"^\s*({_NAME})\s+is\s+(?:hiring|looking|recruiting|seeking)"
    ),  # "Company is hiring"
    re.compile(rf"\b(?:Company|Employer):\s*({_NAME})"),
]
_TOWN_AFTER = r"(?:,|\bin\b)\s*([A-Z][^.\n]{1,60})"


@dataclass
class Extraction:
    employer: str | None
    town: str | None
    recruiter: bool
    excludes_sponsorship: bool


@dataclass
class Prediction:
    verdict: str
    confidence: float
    sponsors: list[str] = field(default_factory=list)
    employer: str | None = None


def extract(advert: str) -> Extraction:
    recruiter = bool(_RECRUITER.search(advert))
    excludes = bool(_EXCLUDES.search(advert))
    employer = town = None
    candidates: list[re.Match[str]] = []
    explicit = _EXPLICIT_CLIENT.search(advert)
    if explicit:  # "X is hiring on behalf of <Client>"
        recruiter = True
        candidates.append(explicit)
    elif recruiter:
        m = _ON_BEHALF.search(advert)
        if m:
            candidates.append(m)
    else:
        for pattern in _PATTERNS:
            m = pattern.search(advert)
            if m:
                candidates.append(m)
                break
    if candidates:
        m = candidates[0]
        employer = m.group(1).strip(" .,-")
        rest = advert[m.end(1) :]
        t = re.match(_TOWN_AFTER, rest)
        if t:
            town = t.group(1).strip()
    return Extraction(
        employer=employer, town=town, recruiter=recruiter, excludes_sponsorship=excludes
    )


def decide(session: Session, employer: str | None, town: str | None, excludes: bool) -> Prediction:
    if not employer:
        return Prediction(
            verdict="advert_excludes_sponsorship" if excludes else "employer_unknown",
            confidence=0.6,
            employer=None,
        )
    result = search_register(session, employer, town=town, limit=5)
    cands = result.candidates
    top = cands[0] if cands else None
    sponsors: list[str] = []
    if top is None or top.score < LIKELY_MIN:
        verdict, confidence = "not_found", round(1 - (top.score / 100 if top else 0) * 0.5, 2)
    else:
        strong = [c for c in cands if c.score >= LICENSED_MIN]
        town_matched = [c for c in strong if c.town_match]
        if len(strong) >= 2 and len(town_matched) != 1:
            verdict, confidence = "ambiguous", 0.5
            sponsors = [c.organisation_name for c in strong]
        else:
            best = town_matched[0] if len(town_matched) == 1 else top
            sponsors = [best.organisation_name]
            if best.score >= LICENSED_MIN:
                verdict, confidence = "licensed_match", round(best.score / 100, 2)
            else:
                verdict, confidence = "likely_match", round(best.score / 100 * 0.8, 2)
    if excludes:
        verdict = "advert_excludes_sponsorship"
    return Prediction(verdict=verdict, confidence=confidence, sponsors=sponsors, employer=employer)


def baseline_predict(
    session: Session, advert: str, oracle_employer: str | None = None, use_oracle: bool = False
) -> Prediction:
    ex = extract(advert)
    employer = oracle_employer if use_oracle else ex.employer
    if use_oracle and oracle_employer is None:
        employer = None
    return decide(session, employer, ex.town, ex.excludes_sponsorship)

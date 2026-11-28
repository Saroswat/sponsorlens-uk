"""Name and town normalisation for matching advert text against register rows.

Normalised names are for *retrieval*: lower-case ASCII words with legal-form suffixes,
punctuation and a leading "the" removed, and "&" spelled "and". Display always uses the
original name.
"""

import re
import unicodedata

# Legal-form suffixes stripped from the end of a name, longest first. "uk" is included so
# "Acme (UK) Ltd" and "Acme UK Limited" both reduce to "acme"; "UK" mid-name is kept.
_SUFFIXES: tuple[tuple[str, ...], ...] = tuple(
    sorted(
        (
            ("limited", "liability", "partnership"),
            ("public", "limited", "company"),
            ("community", "interest", "company"),
            ("limited", "partnership"),
            ("ltd",),
            ("limited",),
            ("plc",),
            ("llp",),
            ("lp",),
            ("uk",),
            ("cic",),
            ("cio",),
            ("inc",),
            ("incorporated",),
        ),
        key=len,
        reverse=True,
    )
)

_TRADING_AS = re.compile(r"\s+(?:t\s*/\s*a|t\.a\.?|trading\s+as)\s+(?=\S)", re.IGNORECASE)
_APOSTROPHES = re.compile(r"['’‘`]")
_NON_WORD = re.compile(r"[^\w\s]|_")
_SPACES = re.compile(r"\s+")


def clean_text(value: str | None) -> str:
    """Collapse internal whitespace and strip. None becomes ''."""
    return _SPACES.sub(" ", value or "").strip()


def _ascii_fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def _words(value: str) -> list[str]:
    text = _ascii_fold(value)
    text = text.replace("&", " and ").replace("+", " and ")
    text = text.replace(".", "")  # "Ltd." -> "ltd", "U.K." -> "uk", "St." -> "st"
    text = _APOSTROPHES.sub("", text)  # "O'Neill's" -> "oneills"
    text = _NON_WORD.sub(" ", text)  # brackets, hyphens, slashes, quotes, commas...
    return text.split()


def normalise_name(name: str | None) -> str:
    """Normalise an organisation name for fuzzy retrieval. Never returns '' for a non-empty name."""
    words = _words(name or "")
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    stripped = True
    while stripped:
        stripped = False
        for suffix in _SUFFIXES:
            n = len(suffix)
            if len(words) > n and tuple(words[-n:]) == suffix:
                words = words[:-n]
                stripped = True
                break
    return " ".join(words)


def normalise_town(town: str | None) -> str:
    """Normalise a town/county string: 'Stoke-on-Trent' and 'STOKE ON TRENT' compare equal."""
    return " ".join(_words(town or ""))


def split_trading_name(name: str) -> tuple[str, str | None]:
    """Split 'Legal Ltd T/A Trading Name' into (legal, trading). Returns (name, None) if no split."""
    cleaned = clean_text(name)
    parts = _TRADING_AS.split(cleaned, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[0].strip(), parts[1].strip()
    return cleaned, None

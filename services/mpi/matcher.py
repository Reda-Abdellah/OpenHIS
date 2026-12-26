"""
Deterministic patient matching algorithm.

Score weights:
  MRN exact match   → 1.0  (immediate certain match)
  firstname         → 0.25  (Jaro-Winkler similarity, phonetic floor)
  lastname          → 0.35  (Jaro-Winkler similarity, phonetic floor)
  birthdate exact   → 0.30
  sex exact         → 0.10
  max without MRN   → 0.99 (never reaches 1.0 to distinguish from MRN match)

Name handling (T-16):
  - Diacritics are transliterated, not dropped ("René" → "rene", not "ren"),
    so accented spellings of the same name score 1.0.
  - Phonetic secondary signal: when two names sound identical (Metaphone)
    but are spelled differently (Catherine/Katherine), the similarity is
    floored at PHONETIC_FLOOR instead of relying on edit distance alone.
    Latin script only.
  - Names in other scripts are compared in their own script (DEF-024), with
    the spelling variants of Arabic folded. There is no transliteration:
    "محمد" and "Mohamed" are not recognised as the same name.

Threshold for duplicate flag: 0.75 (override via MPI_MATCH_THRESHOLD).
"""
import os
import re
import unicodedata
from functools import lru_cache
from typing import List, Tuple

import jellyfish

# Raised from 0.70 (T-16): at 0.70, two patients sharing only birthdate,
# sex and a vaguely similar firstname could be flagged, flooding the
# review queue with false positives.
MATCH_THRESHOLD = float(os.environ.get("MPI_MATCH_THRESHOLD", "0.75"))

# Similarity floor applied when Metaphone codes agree but spelling differs.
PHONETIC_FLOOR = 0.85


# Letters that NFKD does not decompose into a base letter and an accent.
_LETTER_VARIANTS = str.maketrans({
    "ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "ł": "l", "đ": "d",
    "ð": "d", "þ": "th", "ħ": "h", "ı": "i",
    # Arabic: one name, several accepted spellings. NFKD already splits the
    # hamza from its carrier (أ إ آ ؤ ئ), and vowel marks go with the accents.
    "ٱ": "ا", "ى": "ي", "ی": "ي", "ة": "ه", "ک": "ك", "ـ": "",
})

# What people add, drop or swap inside a name: spaces, hyphens, apostrophes,
# dots, commas and invisible formatting characters.
_SEPARATORS = re.compile(
    r"[\s\-\u2010-\u2015'`\u2018\u2019\u02bb\u02bc.,\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]+"
)


def _fold(s) -> str:
    """Lowercase `s` and transliterate its accents (é→e, ñ→n, œ→oe)."""
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.lower().translate(_LETTER_VARIANTS)


@lru_cache(maxsize=200_000)
def search_key(s) -> str:
    """Form under which names and MRNs are searched: folded, no separators.

    Other characters are kept, so a typed `%` or `_` only matches itself.
    """
    return _SEPARATORS.sub("", _fold(s))


def _norm(s) -> str:
    """Comparison key: the letters and digits of `s`, in any script.

    Marks that _fold leaves in place (Indic or Thai vowel signs) are part of
    the name: without them, different names become equal.
    """
    return "".join(c for c in search_key(s) if unicodedata.category(c)[0] in "LMN")


def _name_similarity(a: str, b: str) -> float:
    """Jaro-Winkler similarity on normalised names, floored by phonetics."""
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    score = jellyfish.jaro_winkler_similarity(a, b)
    # Metaphone ignores non-Latin letters: any two Arabic names share its
    # empty code.
    if score < PHONETIC_FLOOR and a.isascii() and b.isascii():
        try:
            if jellyfish.metaphone(a) == jellyfish.metaphone(b):
                score = PHONETIC_FLOOR
        except Exception:
            pass  # phonetics are a bonus signal only — never fail a match on it
    return round(score, 4)


def compute_match_score(a: dict, b: dict) -> float:
    """Return a score in [0.0, 1.0].  1.0 means certain MRN match."""
    if a.get("id") and a.get("id") == b.get("id"):
        return 1.0

    mrn_a = _norm(a.get("mrn", ""))
    mrn_b = _norm(b.get("mrn", ""))
    if mrn_a and mrn_b and mrn_a == mrn_b:
        return 1.0

    score  = _name_similarity(a.get("firstname", ""), b.get("firstname", "")) * 0.25
    score += _name_similarity(a.get("lastname",  ""), b.get("lastname",  "")) * 0.35

    dob_a  = (a.get("birthdate") or "").strip()
    dob_b  = (b.get("birthdate") or "").strip()
    if dob_a and dob_b and dob_a == dob_b:
        score += 0.30

    sex_a = _norm(a.get("sex", ""))
    sex_b = _norm(b.get("sex", ""))
    if sex_a and sex_b and sex_a == sex_b:
        score += 0.10

    return round(min(score, 0.99), 4)


def find_candidates(
    patient: dict,
    pool: List[dict],
    threshold: float = MATCH_THRESHOLD
) -> List[Tuple[dict, float]]:
    """Return (candidate, score) pairs above threshold, excluding self."""
    pid = patient.get("id")
    results = []
    for p in pool:
        if pid is not None and p.get("id") == pid:
            continue
        score = compute_match_score(patient, p)
        if score >= threshold:
            results.append((p, score))
    return sorted(results, key=lambda x: -x[1])

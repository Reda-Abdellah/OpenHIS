"""
Pure-logic tests for services/mpi/matcher.py.

These tests do not touch PostgreSQL or Redis. They verify the deterministic
patient matching algorithm (Jaro-Winkler weights, MRN short-circuit,
self-exclusion in find_candidates).

Score weights (per matcher.py docstring):
  MRN exact match   → 1.0  (immediate certain match)
  firstname         → 0.25 (Jaro-Winkler similarity, phonetic floor)
  lastname          → 0.35 (Jaro-Winkler similarity, phonetic floor)
  birthdate exact   → 0.30
  sex exact         → 0.10
  max without MRN   → 0.99 (capped to distinguish from MRN match)

Name handling (T-16, see docs/adr/0006-mpi-matcher-threshold.md):
  diacritics are transliterated ("René" → "rene"), and Metaphone-equal
  spellings are floored at PHONETIC_FLOOR (0.85).

Threshold for duplicate flag: 0.75 (override via MPI_MATCH_THRESHOLD).
"""
import sys
from pathlib import Path

import pytest


pytestmark = pytest.mark.no_db


@pytest.fixture(autouse=True)
def _ensure_mpi_on_path():
    mpi_path = str(Path(__file__).parent.parent.parent.parent / "services" / "mpi")
    if mpi_path not in sys.path:
        sys.path.insert(0, mpi_path)


# ── _norm ─────────────────────────────────────────────────────────────────────


def test_norm_strips_whitespace_and_punctuation():
    from matcher import _norm
    assert _norm("  John-Smith  ") == "johnsmith"
    assert _norm("O'Brien") == "obrien"
    assert _norm("MRN-001/A") == "mrn001a"


def test_norm_handles_none_and_empty():
    from matcher import _norm
    assert _norm(None) == ""
    assert _norm("") == ""
    assert _norm("   ") == ""


def test_norm_lowercases_and_drops_non_alnum():
    from matcher import _norm
    assert _norm("JOHN_DOE 42!") == "johndoe42"


# ── _name_similarity ──────────────────────────────────────────────────────────


def test_name_similarity_identical_is_one():
    from matcher import _name_similarity
    assert _name_similarity("John", "John") == 1.0


def test_name_similarity_close_typo_is_high():
    from matcher import _name_similarity
    # One-character difference should still score very high
    assert _name_similarity("John", "Jon") > 0.9


def test_name_similarity_completely_different_is_low():
    from matcher import _name_similarity
    assert _name_similarity("John", "Xerxes") < 0.7


def test_name_similarity_empty_input_returns_zero():
    from matcher import _name_similarity
    assert _name_similarity("", "John") == 0.0
    assert _name_similarity("John", "") == 0.0
    assert _name_similarity("", "") == 0.0


def test_name_similarity_is_case_and_punctuation_insensitive():
    from matcher import _name_similarity
    assert _name_similarity("O'Brien", "obrien") == 1.0
    assert _name_similarity("John-Doe", "johndoe") == 1.0


# ── T-16 name handling: diacritics + phonetic floor ──────────────────────────
# Decision record: docs/adr/0006-mpi-matcher-threshold.md


def test_name_similarity_diacritics_transliterated_not_dropped():
    """Accented spellings of the same name are exact after normalisation.

    Before T-16, `_norm` deleted any non-[a-z0-9] character, so "René"
    became "ren" and was penalised by edit distance for a purely
    orthographic difference.
    """
    from matcher import _name_similarity, _norm
    assert _norm("René") == "rene"
    assert _name_similarity("René", "Rene") == 1.0
    assert _name_similarity("José", "Jose") == 1.0
    assert _name_similarity("Müller", "Muller") == 1.0
    assert _name_similarity("García", "Garcia") == 1.0


def test_name_similarity_catherine_katherine_at_least_phonetic_floor():
    """Catherine/Katherine share a Metaphone code (K0RN): even if the
    edit-distance signal degraded, the phonetic floor guarantees ≥ 0.85."""
    from matcher import _name_similarity, PHONETIC_FLOOR
    assert _name_similarity("Catherine", "Katherine") >= PHONETIC_FLOOR


def test_name_similarity_phonetic_floor_pins_low_jw_pairs():
    """Metaphone-equal pairs whose raw Jaro-Winkler falls below the floor
    are pinned at exactly PHONETIC_FLOOR (Youssef/Yusuf JW ≈ 0.81)."""
    from matcher import _name_similarity, PHONETIC_FLOOR
    assert _name_similarity("Youssef", "Yusuf") == PHONETIC_FLOOR
    assert _name_similarity("Mostafa", "Mustapha") == PHONETIC_FLOOR


# ── DEF-024: names in non-Latin scripts ───────────────────────────────────────


@pytest.mark.parametrize("a,b", [
    ("أحمد", "احمد"), ("إبراهيم", "ابراهيم"), ("آمنة", "امنة"), ("ٱلحسن", "الحسن"),  # alef
    ("هدى", "هدي"), ("علی", "علي"),                     # alef maksura, Farsi yeh
    ("فاطمة", "فاطمه"),                                 # ta marbuta
    ("عائشة", "عايشة"), ("لؤي", "لوي"),                 # hamza carriers
    ("مُحَمَّد", "محمد"), ("عبد الرحمٰن", "عبدالرحمن"),       # diacritics, space
    ("محمـــد", "محمد"), ("محمد\u200f", "محمد"),         # tatweel, invisible mark
    ("کریم", "كريم"),                                   # Persian keyboard
    ("ﻣﺤﻤﺪ", "محمد"),                                   # presentation forms
    ("Владимир", "ВЛАДИМИР"), ("Γιώργος", "Γιωργος"),
    ("Lebœuf", "Leboeuf"), ("Sørensen", "Sorensen"), ("Strauß", "Strauss"),
])
def test_spelling_variants_of_one_name_are_identical(a, b):
    from matcher import _name_similarity, _norm
    assert _norm(a) == _norm(b) != ""
    assert _name_similarity(a, b) == 1.0


@pytest.mark.parametrize("a,b", [
    ("محمد", "فاطمة"), ("خالد", "يوسف"), ("王", "李"), ("राम", "रीमा"), ("สมชาย", "สมหญิง"),
])
def test_different_non_latin_names_are_not_pinned_at_the_phonetic_floor(a, b):
    """Metaphone returns '' for these scripts: '' == '' says nothing."""
    from matcher import _name_similarity, PHONETIC_FLOOR
    assert _name_similarity(a, b) < PHONETIC_FLOOR


def test_same_arabic_patient_scores_like_a_latin_one():
    from matcher import compute_match_score
    a = _patient(firstname="محمد", lastname="بن عيسى")
    b = _patient(firstname="مُحَمَّد", lastname="بنعيسي")
    assert compute_match_score(a, b) == 0.99
    assert compute_match_score({**a, "birthdate": None}, {**b, "birthdate": None}) == 0.70


@pytest.mark.parametrize("a,b", [
    ("", ""), (None, None), ("-", "."), ("؟", "؟"), ("ـ", "ـ"), ("\u200f", " "), ("", "محمد"),
])
def test_empty_names_never_count_as_a_match(a, b):
    from matcher import _name_similarity, compute_match_score
    assert _name_similarity(a, b) == 0.0
    blank = dict(birthdate="1980-01-01", sex="M")
    assert compute_match_score(_patient(firstname=a, lastname=a, **blank),
                               _patient(firstname=b, lastname=b, **blank)) == 0.40


def test_name_in_arabic_does_not_match_its_transliteration():
    """Transliteration is out of scope: no score rather than a wrong one."""
    from matcher import _name_similarity
    assert _name_similarity("محمد", "Mohamed") == 0.0


def test_match_threshold_default_is_075():
    """T-16 raised the default duplicate-flag threshold from 0.70 to 0.75
    (ADR-0006); the benchmark CI gate also asserts this."""
    import matcher
    assert matcher.MATCH_THRESHOLD == 0.75


def test_match_threshold_env_override(monkeypatch):
    """MPI_MATCH_THRESHOLD overrides the default at import time.

    A Youssef/Yusuf pair with no sex on record scores
    0.85*0.25 + 0.35 + 0.30 = 0.8625 — flagged at the 0.75 default,
    excluded once the deployment pins the threshold at 0.90.
    """
    import importlib

    import matcher

    query = _patient(id="A", firstname="Youssef", sex=None)
    pool = [_patient(id="B", firstname="Yusuf", sex=None)]

    # Default (0.75): the pair is flagged.
    assert matcher.MATCH_THRESHOLD == 0.75
    assert len(matcher.find_candidates(query, pool)) == 1

    monkeypatch.setenv("MPI_MATCH_THRESHOLD", "0.90")
    try:
        importlib.reload(matcher)
        assert matcher.MATCH_THRESHOLD == 0.90
        assert matcher.find_candidates(query, pool) == []
    finally:
        # Restore the module-level default for the rest of the session.
        monkeypatch.delenv("MPI_MATCH_THRESHOLD", raising=False)
        importlib.reload(matcher)
    assert matcher.MATCH_THRESHOLD == 0.75


# ── compute_match_score ───────────────────────────────────────────────────────


def _patient(**kwargs):
    base = {
        "id": None,
        "mrn": None,
        "firstname": "John",
        "lastname": "Doe",
        "birthdate": "1980-01-01",
        "sex": "M",
    }
    base.update(kwargs)
    return base


def test_compute_match_score_same_id_is_one():
    """Two records that already share an `id` are by definition the same patient."""
    from matcher import compute_match_score
    a = _patient(id="MP001")
    b = _patient(id="MP001", firstname="DIFFERENT", lastname="NAME")
    assert compute_match_score(a, b) == 1.0


def test_compute_match_score_same_mrn_is_one():
    from matcher import compute_match_score
    a = _patient(mrn="MRN-001")
    b = _patient(mrn="MRN-001", firstname="DIFFERENT")
    assert compute_match_score(a, b) == 1.0


def test_compute_match_score_mrn_normalised_for_comparison():
    """MRN comparison normalises whitespace, case and punctuation."""
    from matcher import compute_match_score
    a = _patient(mrn="MRN-001")
    b = _patient(mrn="mrn 001")
    assert compute_match_score(a, b) == 1.0


def test_compute_match_score_full_demographic_match_capped_at_099():
    """All non-MRN fields equal → 0.99 (never 1.0; reserved for MRN match)."""
    from matcher import compute_match_score
    a = _patient()
    b = _patient()
    score = compute_match_score(a, b)
    assert score == 0.99


def test_compute_match_score_completely_different_is_low():
    from matcher import compute_match_score
    a = _patient(firstname="John", lastname="Doe", birthdate="1980-01-01", sex="M")
    b = _patient(firstname="Jane", lastname="Smith", birthdate="1990-05-15", sex="F")
    score = compute_match_score(a, b)
    assert score < 0.30


def test_compute_match_score_typo_close_above_threshold():
    """One-letter typo on firstname should still cross the dup threshold (0.75)."""
    from matcher import compute_match_score, MATCH_THRESHOLD
    a = _patient(firstname="John")
    b = _patient(firstname="Jon")
    score = compute_match_score(a, b)
    assert score >= MATCH_THRESHOLD


def test_compute_match_score_birthdate_match_contributes_030():
    """Demographics-only test: same names, only birthdate differs → 0.30 less."""
    from matcher import compute_match_score
    a = _patient(birthdate="1980-01-01")
    b = _patient(birthdate="1990-01-01")
    full_match = compute_match_score(_patient(), _patient())
    bd_diff   = compute_match_score(a, b)
    # 0.99 cap vs 0.99 - 0.30 = 0.69 (no cap hit)
    assert pytest.approx(full_match - bd_diff, abs=0.01) == 0.30


def test_compute_match_score_sex_match_contributes_010():
    """
    Use a near-but-not-exact name pair so the score stays below the 0.99 cap;
    otherwise the cap masks the true delta produced by the sex weight.
    """
    from matcher import compute_match_score
    base_match = compute_match_score(
        _patient(firstname="Jon", sex="M"),
        _patient(firstname="John", sex="M"),
    )
    sex_diff = compute_match_score(
        _patient(firstname="Jon", sex="M"),
        _patient(firstname="John", sex="F"),
    )
    assert pytest.approx(base_match - sex_diff, abs=0.01) == 0.10


def test_compute_match_score_missing_birthdate_does_not_contribute():
    from matcher import compute_match_score
    a = _patient(birthdate=None)
    b = _patient(birthdate=None)
    score = compute_match_score(a, b)
    # name (0.25 + 0.35) + sex (0.10) = 0.70; no birthdate contribution
    assert pytest.approx(score, abs=0.01) == 0.70


def test_compute_match_score_returns_score_in_unit_interval():
    from matcher import compute_match_score
    score = compute_match_score(_patient(firstname="X"), _patient(firstname="Y"))
    assert 0.0 <= score <= 1.0


# ── find_candidates ───────────────────────────────────────────────────────────


def test_find_candidates_returns_above_threshold_only():
    from matcher import find_candidates
    query = _patient(id="A", firstname="John", lastname="Doe", birthdate="1980-01-01", sex="M")
    pool = [
        _patient(id="B", firstname="John", lastname="Doe", birthdate="1980-01-01", sex="M"),  # 0.99
        _patient(id="C", firstname="Jane", lastname="Smith", birthdate="1990-05-15", sex="F"),  # low
    ]
    hits = find_candidates(query, pool, threshold=0.70)
    assert len(hits) == 1
    assert hits[0][0]["id"] == "B"
    assert hits[0][1] >= 0.70


def test_find_candidates_excludes_self():
    """A query patient that appears in the pool by id must not match itself."""
    from matcher import find_candidates
    query = _patient(id="A")
    pool = [_patient(id="A"), _patient(id="B")]
    hits = find_candidates(query, pool, threshold=0.70)
    ids = [h[0]["id"] for h in hits]
    assert "A" not in ids


def test_find_candidates_sorted_descending_by_score():
    from matcher import find_candidates
    query = _patient(id="Q", firstname="John", lastname="Doe",
                     birthdate="1980-01-01", sex="M")
    pool = [
        _patient(id="low",  firstname="Jonny", lastname="Doe",
                 birthdate="1980-01-02", sex="M"),
        _patient(id="high", firstname="John",  lastname="Doe",
                 birthdate="1980-01-01", sex="M"),
    ]
    hits = find_candidates(query, pool, threshold=0.70)
    scores = [h[1] for h in hits]
    assert scores == sorted(scores, reverse=True)


def test_find_candidates_empty_pool_returns_empty():
    from matcher import find_candidates
    assert find_candidates(_patient(id="A"), [], threshold=0.70) == []


def test_find_candidates_pool_without_ids_does_not_self_filter_query():
    """
    Regression guard (DEF-004): when a query patient has no id (e.g. an
    inbound candidate from a sync event that hasn't been persisted yet),
    pool entries that also lack an id must still be evaluated. The earlier
    `p.get("id") == pid` check silently dropped every candidate when both
    sides were None; the guard is now `pid is not None and ...`.
    """
    from matcher import find_candidates
    query = _patient()  # no id
    pool = [_patient(firstname="John", lastname="Doe",
                     birthdate="1980-01-01", sex="M")]  # no id, identical
    hits = find_candidates(query, pool, threshold=0.70)
    assert hits, "pool entries without ids must not be self-filtered"
    assert hits[0][1] >= 0.70


def test_find_candidates_custom_threshold_excludes_borderline():
    from matcher import find_candidates
    query = _patient(id="A", firstname="John", lastname="Doe",
                     birthdate="1980-01-01", sex="M")
    pool = [_patient(id="B", firstname="John", lastname="Doe",
                     birthdate="1980-01-01", sex="M")]  # ~0.99
    assert len(find_candidates(query, pool, threshold=0.99)) == 1
    assert len(find_candidates(query, pool, threshold=1.0)) == 0

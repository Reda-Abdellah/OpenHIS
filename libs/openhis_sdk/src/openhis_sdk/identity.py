"""
openhis_sdk.identity — is this the patient that the hospital number designates?

A number can be mistyped, corrected, or given to someone else later. Before a clinical
document follows it into a record, the name and the birth date are compared too.
"""
import re
import unicodedata
from typing import Optional

_DATE = re.compile(r"\d{4}(-\d\d){0,2}")

# Letters that NFKD does not decompose, and the spellings of one Arabic name.
_LETTERS = str.maketrans({"œ": "oe", "æ": "ae", "ø": "o", "ı": "i", "ł": "l",
                          "ٱ": "ا", "ى": "ي", "ی": "ي", "ة": "ه", "ک": "ك", "ـ": ""})
_APOSTROPHES = re.compile(r"['`´\u2018\u2019\u02bb\u02bc]")
# Written apart or not, and shared by people who are not related: "Ben Ali", "Benali".
_PARTICLES = frozenset(
    "abd abdel abou abu ait al ben bent bin bint da de del di du el ibn la le ould van von "
    "عبد ابو ابن بن بنت ولد ال".split())
# What a record has before anybody knows who the patient is, as _words() gives it.
_NOBODY = frozenset("unknown unidentified inconu inconue".split())


def _words(text: Optional[str]) -> list[str]:
    """In lower case, without accents nor double letters: Mohammed, Mohamed."""
    text = unicodedata.normalize("NFKD", _APOSTROPHES.sub("", (text or "").casefold()))
    text = "".join(c for c in text if not unicodedata.combining(c)).translate(_LETTERS)
    return [re.sub(r"(.)\1", r"\1", word) for word in re.findall(r"[^\W_]+", text)]


def name_words(person: dict) -> set[str]:
    """Words of `firstname` and `lastname`, whichever way they are written: "BEN ALI Mohammed"
    and "Benali Mohamed" give the same ones. Alone in its field, "Abou" is a name."""
    found = set()
    for words in (_words(person.get("firstname")), _words(person.get("lastname"))):
        if _PARTICLES.issuperset(words):
            found.update(words)
            continue
        start = ""
        for word in words:
            if word in _PARTICLES:
                start += word
            else:
                found.add(start + word)
                start = ""
        found.update([start] if start else [])
    return found


def _written(person: dict) -> set[str]:
    return {*_words(person.get("firstname")), *_words(person.get("lastname"))}


def _contains(longer: dict, shorter: dict) -> bool:
    """One word is not enough, unless it is the whole name of both."""
    return any(
        words(shorter) and words(shorter) <= words(longer)
        and (len(name_words(shorter)) > 1 or words(shorter) == words(longer))
        for words in (name_words, _written))


def _nothing_in_common(one: dict, other: dict) -> bool:
    names = name_words(one), name_words(other)
    return (all(names) and _in_latin(names[0]) == _in_latin(names[1]) and not names[0] & names[1]
            and not (_written(one) & _written(other)) - _PARTICLES)


def _birthdate(person: dict) -> str:
    """"" when it is not known. 1 January stands for the year: an estimate."""
    date = re.sub("(-00|^0000).*", "", person.get("birthdate") or "")
    return date.removesuffix("-01-01") if _DATE.fullmatch(date) else ""


def _in_latin(words: set[str]) -> bool:
    return any("a" <= c <= "z" for word in words for c in word)


def same_person(one: dict, other: dict) -> Optional[bool]:
    """Compare two records that have the same number: {firstname, lastname, birthdate}.

    True: one name contains the other ("Jean Durand", "DURAND Jean-Pierre"), or the birth
    dates are the same. The other one of the two may have an error.
    False: the names differ, and so do the birth dates. Or the names have nothing in common,
    and no birth date, or only its year, says that it is the same person.
    None: they do not say enough, as for a patient registered as "unknown".
    """
    if any(n and n <= _NOBODY for n in (_written(one), _written(other))):
        return None
    if _contains(one, other) or _contains(other, one):
        return True
    born = _birthdate(one), _birthdate(other)
    if all(born):
        if not (born[0].startswith(born[1]) or born[1].startswith(born[0])):
            return False
        if all(len(b) == 10 for b in born):
            return True
    return False if _nothing_in_common(one, other) else None

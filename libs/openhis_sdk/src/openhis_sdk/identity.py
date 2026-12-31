"""
openhis_sdk.identity — is this the patient that the hospital number designates?

A number can be mistyped, corrected, or given to someone else later. Before a clinical
document follows it into a record, the name and the birth date are compared too.
"""
import re
import unicodedata
from typing import Optional

_DATE = re.compile(r"\d{4}(-\d\d){0,2}")


def name_words(person: dict) -> set[str]:
    """Words of `firstname` and `lastname`, without accents, in lower case."""
    text = f"{person.get('firstname') or ''} {person.get('lastname') or ''}"
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return set(re.findall(r"\w+", text.casefold()))


def same_person(one: dict, other: dict) -> Optional[bool]:
    """Compare two records that have the same number: {firstname, lastname, birthdate}.

    True: one name contains the other ("Jean Durand", "DURAND Jean-Pierre"), or the birth
    dates agree ("1980" agrees with any day of it). One of them may have an error.
    False: the birth dates contradict each other, and so do the names.
    None: they do not say enough.
    """
    names = name_words(one), name_words(other)
    if all(names) and (names[0] <= names[1] or names[1] <= names[0]):
        return True
    born = [r.get("birthdate") or "" for r in (one, other)]
    if not all(_DATE.fullmatch(b) for b in born):
        return None
    return born[0].startswith(born[1]) or born[1].startswith(born[0])

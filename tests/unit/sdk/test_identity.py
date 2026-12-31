"""DEF-116, DEF-117: a hospital number alone does not say who a document is about."""
import pytest

from openhis_sdk.identity import same_person


def who(name, birthdate=None):
    first, _, last = name.partition(" ")
    return {"firstname": first, "lastname": last, "birthdate": birthdate}


@pytest.mark.parametrize("one,other,same", [
    (who("Awa Diallo", "1985-03-05"), who("AWA DIALLO", "1985-03-05"), True),
    (who("Awa Diallo", "1985-03-05"), who("Awa Diallo", "1985-05-03"), True),        # typing error
    (who("Awa Diallo", "1985-03-05"), who("Awa Sow", "1985-03-05"), True),           # married
    (who("Jean-Pierre Lefèvre", "1950"), who("Jean LEFEVRE", "1949-01-01"), True),
    (who("Awa Diallo", "1985"), who("Moussa Sow", "1985-03-05"), True),              # may be
    (who("Awa Diallo", "1985-03-05"), who("Moussa Diallo", "1990-01-01"), False),    # a relative
    (who("Mohamed Ali", "1950-01-01"), who("Mohamed Salah", "1990-01-01"), False),
    (who("", "1950-01-01"), who("Mohamed Salah", "1990-01-01"), False),
    (who("Awa Diallo"), who("Moussa Sow", "1990-01-01"), None),
    (who("Awa Diallo", "unknown"), who("Moussa Sow", "1990-01-01"), None),
    ({}, {}, None),
])
def test_same_person(one, other, same):
    assert same_person(one, other) is same
    assert same_person(other, one) is same

"""DEF-116, DEF-117: a hospital number alone does not say who a document is about."""
import pytest

from openhis_sdk.identity import name_words, same_person


def who(name, birthdate=None):
    first, _, last = name.partition(" ")
    return {"firstname": first, "lastname": last, "birthdate": birthdate}


@pytest.mark.parametrize("one,other,same", [
    (who("Awa Diallo", "1985-03-05"), who("AWA DIALLO", "1985-03-05"), True),
    (who("Awa Diallo", "1985-03-05"), who("Awa Diallo", "1985-05-03"), True),        # typing error
    (who("Awa Diallo", "1985-03-05"), who("Awa Sow", "1985-03-05"), True),           # married
    (who("Jean-Pierre Lefèvre", "1950"), who("Jean LEFEVRE", "1949-01-01"), True),
    (who("Awa Diallo"), who("Awa Diallo", "1985-03-05"), True),
    (who("Diallo"), who("Diallo", "1985-03-05"), True),                              # one name
    # Two people who have one thing in common.
    (who("Awa Diallo", "1985-03-05"), who("Moussa Diallo", "1990-01-01"), False),
    (who("Mohamed Ali", "1950-01-01"), who("Mohamed Salah", "1990-01-01"), False),
    (who("Mohamed Mohamed", "1950"), who("Mohamed Ben Ali", "1990"), False),
    (who("Karim Benali", "1990"), who("Karima Benali", "1985"), False),
    (who("Awa Diallo", "1985"), who("Moussa Sow", "1985-03-05"), False),
    (who("Awa Diallo", "1985-01-01"), who("Moussa Sow", "1985-01-01"), False),       # estimates
    (who("", "1950-01-01"), who("Mohamed Salah", "1990-01-01"), False),
    # Nothing in common, and no date to say otherwise.
    (who("Awa Diallo"), who("Moussa Sow", "1990-01-01"), False),
    (who("Awa Diallo", "a date"), who("Moussa Sow", "1990-01-01"), False),
    (who("Fatma Ben Salah"), who("Mohamed Ben Ali", "1980-02-02"), False),
    # Not enough to tell.
    (who("Awa Diallo"), who("Awa Sow", "1990-01-01"), None),
    (who("Awa Diallo", "1985"), who("Awa Sow", "1985-03-05"), None),
    (who("Mohamed Salah"), who("محمد صلاح", "1990-05-01"), None),
    (who("محمد صلاح", "1990-05-01"), who("Mohamed Salah", "1990-05-01"), True),
    (who("محمد صلاح", "1990-05-01"), who("Mohamed Salah", "1950-05-01"), False),
    (who("UNKNOWN UNKNOWN", "1990"), who("Awa Sow", "1972-05-01"), None),
    (who("X INCONNUE", "1990"), who("Awa Sow", "1972-05-01"), False),                # X is a name
    (who("Inconnu INCONNU", "1990"), who("Awa Sow", "1972-05-01"), None),
    (who(" INCONNUE", "1990"), who("Awa Sow", "1972-05-01"), None),
    # "Abou" is a name by itself, and the start of another one.
    (who("Abou Diallo"), who("Aboubacar Diallo", "1980-04-15"), None),
    (who("Abou Diallo", "1980-04-16"), who("Abou-Bakar Diallo", "1980-04-15"), True),
    ({"lastname": "DIALLO ABOU", "birthdate": "1980-04-16"}, who("Abou Diallo", "1980-04-15"), True),
    ({"lastname": "Abou Diallo", "birthdate": "1980-04-16"}, who("Abou Diallo", "1980-04-15"), True),
    (who("Abdel Karimi", "1980-01-01"), who("Abdelkader Karimi", "1980"), None),
    (who("Ben Traore"), who("Benjamin Traore", "1980-04-15"), None),
    (who(" Ben Ali", "1950"), who("Fatma Ben Ali", "1990"), False),                  # her father
    # Dates that nobody knows.
    (who("Awa Diallo", "0000-00-00"), who("Awa Sow", "1990-02-02"), None),
    (who("Awa Diallo", "1990-00-00"), who("Awa Sow", "1990-02-02"), None),
    (who(""), who("Awa Sow", "1972-05-01"), None),
    ({}, {}, None),
])
def test_same_person(one, other, same):
    assert same_person(one, other) is same
    assert same_person(other, one) is same


@pytest.mark.parametrize("one,other", [
    ("Mohamed BEN ALI", "Mohammed Benali"),
    ("Amine EL-AMRANI", "Amine Elamrani"),
    ("Awa N'DIAYE", "Awa Ndiaye"),
    ("Paul LEBOEUF", "Paul Lebœuf"),
    ("Paul LE BOEUF", "Paul Lebœuf"),
    ("Karim Abd el Kader", "Karim Abdelkader"),
    ("فاطمة بن علي", "فاطمه بنعلي"),
    ("أحمد عبد الله", "احمد عبدالله"),
])
def test_one_name_and_its_spellings(one, other):
    assert name_words(who(one)) == name_words(who(other))


@pytest.mark.parametrize("one,other", [
    ("Karim Benali", "Karima Benali"), ("Amine Sow", "Amina Sow"), ("Fatima Sow", "Fatiha Sow"),
])
def test_the_names_of_a_brother_and_a_sister(one, other):
    assert name_words(who(one)) != name_words(who(other))

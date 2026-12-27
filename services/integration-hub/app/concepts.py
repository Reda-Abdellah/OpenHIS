"""Which concept of the site's OpenMRS dictionary can hold a laboratory result."""
from app.services import openmrs


class Refused(Exception):
    """This result cannot be passed on as the laboratory gave it."""


async def find_concept(source: str, code: str, label: str,
                       datatypes: tuple[str, ...], unit: str | None) -> dict:
    """The one concept mapped to this code that has one of these datatypes and,
    for a number, this unit. label names the code in the error messages.

    OpenMRS keeps the number without its unit and shows it with the unit of the
    concept: 79 g/L would become 79 g/dL. It must be refused here.
    """
    concepts = await openmrs.find_concepts(source, code) if source else []
    if not concepts:
        raise Refused(f"OpenMRS has no concept for code {label}")
    concepts = [c for c in concepts if _says_no_more(c, code)]
    if not concepts:
        raise Refused(f"OpenMRS only has a more specific concept for code {label}")

    usable = [c for c in concepts if c["datatype"]["name"] in datatypes]
    if not usable:
        known = "/".join(sorted({c["datatype"]["name"] for c in concepts}))
        raise Refused(f"OpenMRS takes {known} values for code {label}, "
                      f"this result is {datatypes[0]}")

    known = "/".join(c["units"] or "no unit" for c in usable)
    usable = [c for c in usable
              if c["datatype"]["name"] != "Numeric" or _unit(c["units"]) == _unit(unit)]
    if not usable:
        raise Refused(f"OpenMRS holds code {label} in {known}, "
                      f"this result is in {unit or 'no unit'}")
    if len(usable) > 1:
        raise Refused(f"{len(usable)} OpenMRS concepts match code {label}")
    return usable[0]


def _says_no_more(concept: dict, code: str) -> bool:
    """False if the concept is narrower than the code: the record would then say
    more than the laboratory did."""
    return any(m["conceptMapType"]["name"] in ("SAME-AS", "BROADER-THAN")
               for m in concept["mappings"] if m["conceptReferenceTerm"]["code"] == code)


def _unit(text: str | None) -> str:
    """Hide spelling differences only: l or L, 10*3 or 10^3, µ or u. Case matters
    elsewhere (G/L is not g/L)."""
    return (text or "").replace(" ", "").translate(str.maketrans("l*µμ", "L^uu"))

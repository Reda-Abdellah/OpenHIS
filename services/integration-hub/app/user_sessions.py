"""
A user is deactivated → the sessions open in OpenMRS and OpenELIS end (DEF-075).

Both ask Keycloak at the sign-in only. The username is the one thing that both
know of the Keycloak account; Keycloak does not let anyone change it.
"""
from app import delivery
from app.config import is_deployed
from app.delivery import Route
from app.services import openelis, openmrs

# profile → delivery route
_APPS = {"emr": "openmrs-sessions", "laboratory": "openelis-sessions"}


async def close_all(event: dict) -> None:
    """Bus handler. An application that does not answer is tried again later."""
    for profile, route in _APPS.items():
        if is_deployed(profile):
            await delivery.deliver(route, event["username"], {"username": event["username"]})


delivery.ROUTES |= {
    "openmrs-sessions": Route("User", "hub→omrs", "sessions_closed", "sessions_not_closed",
                              lambda user: openmrs.close_sessions(user["username"])),
    "openelis-sessions": Route("User", "hub→oe", "sessions_closed", "sessions_not_closed",
                               lambda user: openelis.close_sessions(user["username"])),
}

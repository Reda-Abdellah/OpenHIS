"""
Odoo XML-RPC client.

Uses the standard xmlrpc.client (sync) wrapped in asyncio.to_thread so it
doesn't block the event loop.

Note: Odoo XML-RPC does not support Bearer tokens. This client authenticates
with the Odoo admin user via ODOO_ADMIN_PASS. This is separate from the Keycloak
SSO flow that end-users use to log into the Odoo web interface.

Every function except the health checks raises on failure (adapter contract §6).
"""
import asyncio
import logging
import xmlrpc.client
from app.config import ODOO_URL, ODOO_DB, ODOO_ADMIN_PASS
from app.services import patient_mrn

log = logging.getLogger("hub.odoo")

_ODOO_ADMIN_LOGIN = "admin"


def _common() -> xmlrpc.client.ServerProxy:
    return xmlrpc.client.ServerProxy(f"{ODOO_URL}/xmlrpc/2/common")


def _models() -> xmlrpc.client.ServerProxy:
    return xmlrpc.client.ServerProxy(f"{ODOO_URL}/xmlrpc/2/object")


def _version() -> dict:
    return _common().version()


def _authenticate() -> int:
    uid = _common().authenticate(ODOO_DB, _ODOO_ADMIN_LOGIN, ODOO_ADMIN_PASS, {})
    if not uid:
        raise RuntimeError("Odoo refused the admin login (check ODOO_ADMIN_PASS)")
    return uid


def health_check() -> bool:
    """Synchronous: return True if Odoo version() call succeeds."""
    try:
        v = _version()
        return bool(v.get("server_version"))
    except Exception:
        return False


async def async_health_check() -> bool:
    return await asyncio.to_thread(health_check)


def _upsert_patient_sync(patient: dict) -> str:
    """Find or create a res.partner in Odoo for this FHIR Patient.
    Uses the MRN as the external reference (ref field).
    Returns the Odoo partner id as a string; raises on failure.
    """
    uid = _authenticate()

    mrn = patient_mrn(patient)
    name_part = (patient.get("name") or [{}])[0]
    given = (name_part.get("given") or [""])[0]
    family = name_part.get("family") or ""
    full_name = f"{given} {family}".strip() or mrn or "Unknown"

    models = _models()

    if mrn:
        existing = models.execute_kw(
            ODOO_DB, uid, ODOO_ADMIN_PASS,
            "res.partner", "search", [[["ref", "=", mrn]]],
        )
        if existing:
            log.debug("Odoo partner %s already exists for MRN %s", existing[0], mrn)
            return str(existing[0])

    partner_id = models.execute_kw(
        ODOO_DB, uid, ODOO_ADMIN_PASS,
        "res.partner", "create",
        [{"name": full_name, "ref": mrn, "is_company": False}],
    )
    log.info("Odoo res.partner/%s created for MRN %s (%s)", partner_id, mrn, full_name)
    return str(partner_id)


async def upsert_patient(patient: dict) -> str:
    """Async wrapper — find or create a res.partner in Odoo for this FHIR Patient."""
    return await asyncio.to_thread(_upsert_patient_sync, patient)

import os

OPENMRS_URL  = os.environ.get("OPENMRS_URL",  "http://openmrs:8080")
OPENELIS_URL = os.environ.get("OPENELIS_URL", "http://openelis:8080")
OPENELIS_USER     = os.environ.get("OPENELIS_USER", "admin")
OPENELIS_PASSWORD = os.environ.get("OPENELIS_PASSWORD", "adminADMIN!")
ODOO_URL     = os.environ.get("ODOO_URL",     "http://odoo:8069")
ODOO_DB      = os.environ.get("ODOO_DB",      "odoo")
ODOO_ADMIN_PASS = os.environ.get("ODOO_ADMIN_PASS", "")

POLL_INTERVAL_S = int(os.environ.get("POLL_INTERVAL_S", "60"))
ROOT_PATH       = os.environ.get("ROOT_PATH", "")
AUDIT_DB_PATH   = os.environ.get("AUDIT_DB_PATH", "/data/hub-audit.db")
REDIS_URL       = os.environ.get("REDIS_URL", "")
MPI_URL         = os.environ.get("MPI_URL", "http://mpi:8007")

# Active profiles. Empty means unknown: every module is then assumed deployed.
_PROFILES = {p.strip() for p in os.environ.get("OPENHIS_PROFILES", "").split(",") if p.strip()}


def is_deployed(profile: str) -> bool:
    """False when this deployment does not run the module: having nowhere to
    send an item is then not a failure."""
    return not _PROFILES or profile in _PROFILES

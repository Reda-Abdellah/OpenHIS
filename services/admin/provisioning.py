"""
Closes the accounts of a deactivated user in the host applications.

Nothing to do for a new user: OpenMRS, OpenELIS and Odoo make the account, with
the rights of its Keycloak roles, when the user signs in for the first time.
"""
import logging
import os
import xmlrpc.client

log = logging.getLogger("admin.provisioning")

ODOO_URL     = os.environ.get("ODOO_URL",     "http://odoo:8069")
ODOO_DB      = os.environ.get("ODOO_DB",      "odoo")
ODOO_ADMIN_PASS = os.environ.get("ODOO_ADMIN_PASS", "")


async def deprovision_user(keycloak_id: str) -> None:
    """
    Disable the user in host applications.
    Does not hard-delete — preserves audit trail.
    Keycloak must already be disabled before calling this.
    """
    # Host apps pick up the disabled state on next OIDC token validation.
    # For Odoo (XML-RPC), explicitly archive the user.
    try:
        common = xmlrpc.client.ServerProxy(f"{ODOO_URL}/xmlrpc/2/common")
        models = xmlrpc.client.ServerProxy(f"{ODOO_URL}/xmlrpc/2/object")
        uid = common.authenticate(ODOO_DB, "admin", ODOO_ADMIN_PASS, {})
        if uid:
            existing = models.execute_kw(
                ODOO_DB, uid, ODOO_ADMIN_PASS,
                "res.users", "search",
                [[["oauth_uid", "=", keycloak_id]]]
            )
            if existing:
                models.execute_kw(
                    ODOO_DB, uid, ODOO_ADMIN_PASS,
                    "res.users", "write",
                    [existing, {"active": False}]
                )
        else:
            log.warning("Odoo refuses ODOO_ADMIN_PASS: account of user %s not closed", keycloak_id)
    except Exception as e:
        log.warning("Odoo deprovision failed for user %s: %s", keycloak_id, e)

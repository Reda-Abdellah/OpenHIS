"""
User lifecycle management — single plane for creating, updating, and
disabling platform users across Keycloak and all host applications.

POST   /api/identity/users             — create user in Keycloak
PATCH  /api/identity/users/{id}/roles  — replace realm roles
DELETE /api/identity/users/{id}        — disable user everywhere

All write routes require the `admin` realm role.
Keycloak is the source of truth; this router is a façade over the Admin REST API.
If Keycloak is unreachable, POST returns 503.
"""
import logging
import os

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from jwt_auth import require_roles
from database import audit
import keycloak_client
import provisioning

log = logging.getLogger("admin.identity")

REDIS_URL = os.environ.get("REDIS_URL", "")

router = APIRouter(prefix="/api/identity", tags=["identity"])


class CreateUserRequest(BaseModel):
    username:           str
    email:              str
    first_name:         str
    last_name:          str
    roles:              list[str]   # Keycloak realm roles
    temporary_password: str = Field(min_length=1)


async def _publish(event_type: str, payload: dict) -> bool:
    """Best-effort Redis event publish. False when the event is lost."""
    if not REDIS_URL:
        return False
    try:
        import json, redis.asyncio as aioredis, datetime
        from datetime import timezone
        r = aioredis.from_url(REDIS_URL, decode_responses=True)
        await r.xadd("openhis:events", {
            "type":    event_type,
            "source":  "admin",
            "payload": json.dumps(payload),
            "ts":      datetime.datetime.now(timezone.utc).isoformat(),
        })
        await r.aclose()
        return True
    except Exception as e:
        log.warning("Event publish failed: %s", e)
        return False


@router.post("/users", status_code=201)
async def create_user(
    body: CreateUserRequest,
    claims: dict = Depends(require_roles("admin")),
):
    """Create a user in Keycloak and give the roles. Each application makes its own account at the first sign-in."""
    try:
        kc_id = await keycloak_client.create_user(body)
    except keycloak_client.UserRefused as e:
        raise HTTPException(e.status_code, str(e))
    except Exception as e:
        raise HTTPException(503, f"Keycloak unavailable: {e}")

    await keycloak_client.assign_roles(kc_id, body.roles)

    await _publish("identity.user-created", {"keycloak_id": kc_id, "roles": body.roles})
    audit(claims.get("preferred_username", "unknown"), "user-created",
          target=kc_id, detail=f"username={body.username} roles={body.roles}")

    return {"id": kc_id, "status": "created"}


@router.patch("/users/{user_id}/roles")
async def update_roles(
    user_id: str,
    body: dict,
    claims: dict = Depends(require_roles("admin")),
):
    """Replace all realm roles for a user."""
    roles = body.get("roles", [])
    try:
        await keycloak_client.set_roles(user_id, roles)
    except Exception as e:
        raise HTTPException(503, f"Keycloak unavailable: {e}")
    audit(claims.get("preferred_username", "unknown"), "user-roles-updated",
          target=user_id, detail=f"roles={roles}")
    # Host apps pick up new roles on next OIDC token refresh — no action needed.
    return {"status": "updated"}


@router.delete("/users/{user_id}")
async def deactivate_user(
    user_id: str,
    claims: dict = Depends(require_roles("admin")),
):
    """Disable a user, in Keycloak first: no new token is given. The
    integration-hub then ends the sessions open in OpenMRS and OpenELIS."""
    try:
        user = await keycloak_client.get_user(user_id)
        if user:
            await keycloak_client.disable_user(user_id)
    except Exception as e:
        raise HTTPException(503, f"Keycloak unavailable: {e}")
    if not user:
        raise HTTPException(404, "User not found")

    await provisioning.deprovision_user(user_id)
    audit(claims.get("preferred_username", "unknown"), "user-disabled",
          target=user_id)
    if not await _publish("identity.user-disabled",
                          {"keycloak_id": user_id, "username": user["username"]}):
        raise HTTPException(503, "The user is disabled, but may still be working in OpenMRS or "
                                 "OpenELIS: the event bus does not answer. Try again.")

    return {"status": "disabled"}


@router.get("/users/{user_id}", dependencies=[Depends(require_roles("admin"))])
async def get_user(user_id: str):
    """Fetch a user from Keycloak."""
    try:
        user = await keycloak_client.get_user(user_id)
    except Exception as e:
        raise HTTPException(503, f"Keycloak unavailable: {e}")
    if not user:
        raise HTTPException(404, "User not found")
    return user

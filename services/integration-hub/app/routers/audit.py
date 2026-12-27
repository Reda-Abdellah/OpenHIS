from fastapi import APIRouter, Depends, Query
from openhis_sdk.auth import require_roles

from app.db.audit import query_events
from app.db import retry_queue

router = APIRouter(prefix="/api/audit", tags=["audit"],
                   dependencies=[Depends(require_roles("admin"))])


@router.get("")
async def get_audit(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    event_type: str = Query(""),
    resource_type: str = Query(""),
):
    """Return paginated audit log entries, newest first."""
    events = await query_events(
        limit=limit,
        offset=offset,
        event_type=event_type,
        resource_type=resource_type,
    )
    return {
        "count": len(events),
        "retry_queue_depth": await retry_queue.depth(),
        "events": events,
    }

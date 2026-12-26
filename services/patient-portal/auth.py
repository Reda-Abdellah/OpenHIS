import datetime, time, uuid
from fastapi import Header, HTTPException
from database import get_db, row_to_dict

SESSION_TTL_HOURS = int(__import__('os').environ.get('SESSION_TTL_HOURS', '24'))

# Sign-in asks for an MRN and a birth date, so guessing the date has to be slow:
# after MAX_FAILURES wrong answers the MRN is blocked for BLOCK_S, then twice as
# long after each further one, up to MAX_BLOCK_S. Failures are forgotten
# MAX_BLOCK_S after the block ends. A guesser gets about 7 dates a day.
#
# The count is per MRN only. Client addresses are not used: many patients can
# share one (hospital network, proxy), so blocking it would shut them all out.
# The price: anyone who knows an MRN can block its sign-in for a while. Sessions
# already open are not affected.
MAX_FAILURES = 5
BLOCK_S      = 15 * 60
MAX_BLOCK_S  = 24 * 3600


def create_session(patient_id: str, patient_mrn: str, patient_name: str) -> str:
    token     = str(uuid.uuid4())
    now       = datetime.datetime.now(datetime.timezone.utc)
    expires   = (now + datetime.timedelta(hours=SESSION_TTL_HOURS)
                 ).isoformat(timespec='seconds')
    with get_db() as db:
        db.execute(
            "INSERT INTO sessions(id,patient_id,patient_mrn,patient_name,expires_at)"
            " VALUES(?,?,?,?,?)",
            (token, patient_id, patient_mrn, patient_name, expires)
        )
    return token


def validate_session(token: str) -> dict | None:
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM sessions WHERE id=? AND expires_at>?",
            (token, now)
        ).fetchone()
        if row:
            db.execute("UPDATE sessions SET last_seen=? WHERE id=?", (now, token))
            return dict(row)
    return None


def delete_session(token: str):
    with get_db() as db:
        db.execute("DELETE FROM sessions WHERE id=?", (token,))


def record_login(mrn: str, ok: bool) -> int:
    """Count a sign-in whose answer was just checked.

    Returns the seconds left when the MRN is blocked: the caller must then
    refuse without telling whether the answer was right. Returns 0 otherwise.
    """
    key = mrn.casefold()
    now = int(time.time())
    with get_db() as db:
        # Read and count under one write lock: guesses can arrive in parallel.
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT failures, blocked_until FROM login_failures"
            " WHERE mrn=? AND blocked_until>?", (key, now - MAX_BLOCK_S)
        ).fetchone()
        failures, blocked_until = row if row else (0, 0)
        if blocked_until > now:
            return blocked_until - now
        if ok:
            db.execute("DELETE FROM login_failures WHERE mrn=?", (key,))
            return 0
        failures += 1
        block = (min(BLOCK_S * 2 ** (failures - MAX_FAILURES), MAX_BLOCK_S)
                 if failures >= MAX_FAILURES else 0)
        db.execute("INSERT OR REPLACE INTO login_failures VALUES(?,?,?)",
                   (key, failures, now + block))
    return 0


def purge_expired():
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
    with get_db() as db:
        db.execute("DELETE FROM sessions WHERE expires_at<?", (now,))
        db.execute("DELETE FROM login_failures WHERE blocked_until<=?",
                   (int(time.time()) - MAX_BLOCK_S,))


async def require_auth(authorization: str = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Authentication required",
                            headers={"WWW-Authenticate": "Bearer"})
    token   = authorization[7:].strip()
    session = validate_session(token)
    if not session:
        raise HTTPException(401, "Session expired or invalid",
                            headers={"WWW-Authenticate": "Bearer"})
    return session

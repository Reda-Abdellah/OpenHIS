"""
Orthanc Python plugin – tells of every stored instance:
  1. the AI Controller       → triggers AI pipeline rules
  2. the integration hub     → creates a FHIR ImagingStudy resource, bus event
Orthanc keeps a log of what it receives in its database. One thread for each
target follows it, and keeps its place there too: a target that is down for an
hour, or a power cut, delays the news and loses none.

Both downstream targets now enforce JWT (the AI controller via middleware,
the hub's event-ingest routes via the internal-sync role), so each POST
carries a Keycloak client-credentials bearer token for the orthanc-sa
service account.  Token handling is fail-soft: if Keycloak is unreachable
the request is sent unauthenticated and only a warning is logged — DICOM
ingestion itself is never blocked.

Runs inside Orthanc's embedded Python: stdlib only (urllib, no httpx).
"""
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import os
from typing import Optional

import orthanc

AI_CONTROLLER_URL = os.environ.get("AI_CONTROLLER_URL", "http://ai-controller:8000")
FHIR_BRIDGE_URL   = os.environ.get("FHIR_BRIDGE_URL", "")   # empty = disabled

# Keycloak client-credentials (service account orthanc-sa, internal-sync role).
# An empty token URL disables auth entirely — requests go out bare, matching
# the pre-auth behaviour for deployments without Keycloak.
KC_TOKEN_URL     = os.environ.get("ORTHANC_KC_TOKEN_URL", "")
KC_CLIENT_ID     = os.environ.get("ORTHANC_KC_CLIENT_ID", "orthanc-sa")
KC_CLIENT_SECRET = os.environ.get("ORTHANC_KC_CLIENT_SECRET", "")

_TOKEN_SKEW_S = 60          # refresh this many seconds before real expiry
_token_lock = threading.Lock()
_token_cache: dict = {"token": None, "expires_at": 0.0}


# ── Keycloak service-account token (cached, fail-soft) ─────────────────────────

def _get_token(force_refresh: bool = False) -> Optional[str]:
    """
    Return a cached bearer token for the orthanc-sa service account,
    fetching a fresh one when missing/expired or when *force_refresh* is set.

    Fail-soft by design: any Keycloak error logs ONE clear warning and
    returns None so the notify threads still POST (unauthenticated) and
    DICOM ingestion never breaks when Keycloak is down.
    """
    if not KC_TOKEN_URL:
        return None
    with _token_lock:
        now = time.time()
        if (
            not force_refresh
            and _token_cache["token"]
            and now < _token_cache["expires_at"] - _TOKEN_SKEW_S
        ):
            return _token_cache["token"]
        try:
            body = urllib.parse.urlencode({
                "grant_type":    "client_credentials",
                "client_id":     KC_CLIENT_ID,
                "client_secret": KC_CLIENT_SECRET,
            }).encode()
            req = urllib.request.Request(
                KC_TOKEN_URL,
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read())
            _token_cache["token"] = data["access_token"]
            _token_cache["expires_at"] = now + float(data.get("expires_in", _TOKEN_SKEW_S))
            return _token_cache["token"]
        except Exception as e:  # fail soft — never block DICOM ingestion on auth
            _token_cache["token"] = None
            _token_cache["expires_at"] = 0.0
            orthanc.LogWarning(
                f"[plugin] Keycloak token fetch failed ({KC_TOKEN_URL}, "
                f"client {KC_CLIENT_ID}) — continuing without auth: {e}"
            )
            return None


# ── shared helper ──────────────────────────────────────────────────────────────

def _do_post(url: str, payload: bytes, token: Optional[str], timeout: int) -> None:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout):
        pass


def _post_json(url: str, data: dict, timeout: int = 8) -> None:
    """
    POST a JSON payload with a service-account bearer token (when Keycloak
    is configured).  On 401 the cached token is discarded and the request
    retried once with a fresh one.  Raises on HTTP/network error.
    """
    payload = json.dumps(data).encode()
    try:
        _do_post(url, payload, _get_token(), timeout)
    except urllib.error.HTTPError as e:
        if e.code != 401 or not KC_TOKEN_URL:
            raise
        orthanc.LogWarning(f"[plugin] 401 from {url} — refreshing token and retrying once")
        _do_post(url, payload, _get_token(force_refresh=True), timeout)


# ── targets ────────────────────────────────────────────────────────────────────

# name → (URL, key of the instance id in the message)
TARGETS = {
    "ai-controller": (f"{AI_CONTROLLER_URL}/api/trigger-instance", "instance_id"),
}
if FHIR_BRIDGE_URL:
    TARGETS["integration-hub"] = (f"{FHIR_BRIDGE_URL}/api/events/dicom-stored", "instanceId")

# Where each target is in the log. Not a "global property" of Orthanc: those
# belong to one server id, and a container gets another one when it is replaced.
PLACES = "openhis-announced"

RETRY_DELAY_S = 10
# A target that answers an error for one instance must not wait for ever: the next
# ones would never be announced.
MAX_REFUSALS  = 30

_stopping = threading.Event()
_news     = threading.Event()


def _is_deleted(instance_id: str) -> bool:
    try:
        orthanc.RestApiGet(f"/instances/{instance_id}")
    except orthanc.OrthancException as e:
        return e.args[0] == orthanc.ErrorCode.UNKNOWN_RESOURCE
    return False


def _announce(name: str, url: str, key: str, instance_id: str) -> None:
    """Returns once the target has the news, or has refused it MAX_REFUSALS times,
    or the instance is no longer in Orthanc."""
    refusals = 0
    while not _stopping.is_set():
        try:
            _post_json(url, {key: instance_id})
            orthanc.LogInfo(f"[plugin] {name} notified: {instance_id}")
            return
        except Exception as e:
            if isinstance(e, urllib.error.HTTPError) and e.code not in (401, 403):
                if _is_deleted(instance_id):
                    orthanc.LogWarning(f"[plugin] {instance_id} was deleted, {name} not notified")
                    return
                refusals += 1
            if refusals >= MAX_REFUSALS:
                orthanc.LogError(f"[plugin] {name} refuses {instance_id}, not announced: {e}")
                return
            orthanc.LogWarning(f"[plugin] {name} not notified of {instance_id}, will retry: {e}")
        _stopping.wait(RETRY_DELAY_S)


def _follow(name: str) -> None:
    """Announce to one target what the log of Orthanc has after its place."""
    url, key = TARGETS[name]
    place = orthanc.GetKeyValue(PLACES, name)
    if place is None:       # first start: the images of before were announced in their time
        place = str(json.loads(orthanc.RestApiGet("/changes?last"))["Last"]).encode()
        orthanc.StoreKeyValue(PLACES, name, place)
    done = int(place)
    while not _stopping.is_set():
        _news.clear()
        page = json.loads(orthanc.RestApiGet(f"/changes?since={done}&limit=100"))
        for change in page["Changes"]:
            if change["ChangeType"] == "NewInstance":
                _announce(name, url, key, change["ID"])
                if _stopping.is_set():
                    return
            done = change["Seq"]
            orthanc.StoreKeyValue(PLACES, name, str(done).encode())
        if page["Done"]:
            _news.wait(RETRY_DELAY_S)


def _follow_for_ever(name: str) -> None:
    while not _stopping.is_set():
        try:
            _follow(name)
        except Exception as e:          # the database of Orthanc, for instance
            orthanc.LogError(f"[plugin] {name}: {e}")
            _stopping.wait(RETRY_DELAY_S)


# ── Orthanc callbacks ──────────────────────────────────────────────────────────

_threads: list = []


def on_change(change_type, level, resource_id) -> None:
    if change_type == orthanc.ChangeType.ORTHANC_STARTED:
        for name in TARGETS:
            _threads.append(threading.Thread(target=_follow_for_ever, args=(name,), name=name))
            _threads[-1].start()
    elif change_type == orthanc.ChangeType.ORTHANC_STOPPED:
        _stopping.set()
        _news.set()
        for thread in _threads:
            thread.join()
    elif change_type == orthanc.ChangeType.NEW_INSTANCE:
        _news.set()


# ── registration ───────────────────────────────────────────────────────────────

orthanc.RegisterOnChangeCallback(on_change)
for _name, (_url, _) in TARGETS.items():
    orthanc.LogInfo(f"[plugin] {_name}: {_url}")
orthanc.LogInfo(
    "[plugin] Keycloak auth         : "
    + (f"{KC_TOKEN_URL} (client {KC_CLIENT_ID})" if KC_TOKEN_URL else "(disabled — unauthenticated)")
)

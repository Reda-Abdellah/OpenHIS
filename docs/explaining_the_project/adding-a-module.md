# Adding a Module to OpenHIS

Two ways: an **adapter** connects an existing application; a **native service** is new code of
this repository. Clinical logic belongs to the application, never here:
see [concepts.md](concepts.md).

---

## Option A — Adapter for a third-party application

Use this to connect an existing open-source application (pharmacy, scheduling…). The rules are in
[adapter-contract.md](adapter-contract.md); this is the order of the work.

1. **The adapter**: `services/integration-hub/app/services/<app>.py`. Async functions that call
   the application, and raise when it refuses: `health_check()`, then what the flow needs, such as
   `upsert_patient(patient)`.
2. **Its address and its account**: in `services/integration-hub/app/config.py`, in the `env` block
   of `services/integration-hub/openhis.service.json`, in `compose/`, and in `.env.example`.
3. **The flow**: in `services/integration-hub/app/worker.py`. Send through `app/delivery.py`, which
   writes the audit log and tries again for a week. Publish an event when others need the news.
4. **The containers**: a file in `compose/profiles/`, see [profile-contract.md](profile-contract.md).
5. **The tests**: in `tests/unit/integration-hub/`, with the application replaced by `respx`. Then a
   scenario in `tests/e2e/`, with the real one.

---

## Option B — New native service

### 1. Create it

```bash
opm add-service my-service --profile analytics --port 8099
```

This creates `services/my-service/` with `main.py`, `Dockerfile`, `requirements.txt` and
`openhis.service.json`, and prints what to add to the compose file. The service already checks the
token and the role of the user, writes structured logs, has `/metrics` and `/api/health`, and
refuses to start when a setting is missing. The full rules are in
[service-contract.md](service-contract.md).

### 2. Use the shared SDK

```python
from openhis_sdk.auth import JWTMiddleware, require_roles
from openhis_sdk.bus import BusConsumer, publish_event
from openhis_sdk.logging import configure
from openhis_sdk.retry import with_retry
```

Never copy this code into a service: CI refuses it.

**Every route has its roles**, with `Depends(require_roles(...))`: a patient also has a valid token.

### 3. Receive events

```python
async def on_patient(payload: dict) -> None:
    ...                       # may run twice for the same event: it must give the same result

consumer = BusConsumer(
    redis_url=REDIS_URL, group="my-service", consumer="my-service-1",
    handlers={"patient.synced": on_patient},
)
# in lifespan(), before `yield`:
task = asyncio.create_task(consumer.run())
```

An event is done when the function returns. When it raises, it comes back later, for an hour, then
goes to `openhis:events:dlq` ([ADR 0005](../adr/0005-bus-dead-letter-semantics.md)). Write the names
of the events in `bus` in the manifest.

### 4. Tests

- `tests/unit/my-service/`: every route and every event.
- `tests/auth/harness.py`: add the service to `SERVICES`. The suite then calls each of its routes
  without a token and with the account of a patient.

### 5. Start it

Add what `opm add-service` printed to the compose file, then:

```bash
opm nginx
make up-build
```

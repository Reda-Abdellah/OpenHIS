import asyncio, logging, os, sys
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse
import alerts
from database import init_db, get_db, delete_audit_before
from routers import services, audit as audit_router, announcements, registry, platform, events as events_router, identity
import log_config
from openhis_sdk.retention import audit_retention_days, prune_audit_log

log_config.configure("admin")
# One line for each check of each service, each minute, and the secret address of the webhook.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger('admin')

ROOT_PATH = os.environ.get('ROOT_PATH', '')

_REQUIRED_ENV = ["KEYCLOAK_URL"]


def _check_env() -> None:
    missing = [k for k in _REQUIRED_ENV if not os.getenv(k)]
    if missing:
        sys.exit(f"FATAL: Missing required env vars: {', '.join(missing)}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    _check_env()
    init_db()
    from routers.registry import seed_services
    seed_services()
    alerts.webhook()
    tasks = [asyncio.create_task(alerts.watch()), asyncio.create_task(prune_audit_log(
        audit_retention_days(), lambda date: asyncio.to_thread(delete_audit_before, date)))]
    # DEF-002: bridge bus events (patient.synced) into the admin audit log.
    # Guarded on REDIS_URL so unit tests / minimal stacks boot without Redis.
    if os.environ.get("REDIS_URL"):
        import bus_consumer
        tasks.append(asyncio.create_task(bus_consumer.build_consumer().run()))
        log.info("Admin bus consumer started (patient.synced -> audit_log)")
    log.info("Admin Dashboard v2.0 ready (Keycloak-only auth)")
    yield
    for task in tasks:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


from openhis_sdk.metrics import MetricsMiddleware, metrics_router

app = FastAPI(title="Admin Dashboard", version="2.0.0", root_path=ROOT_PATH, lifespan=lifespan)
app.add_middleware(MetricsMiddleware, service="admin")
app.include_router(metrics_router)

app.include_router(services.router)
app.include_router(audit_router.router)
app.include_router(announcements.router)
app.include_router(registry.router)
app.include_router(platform.router)
app.include_router(events_router.router)
app.include_router(identity.router)

STATIC_DIR = os.path.join(os.path.dirname(__file__), 'static')
app.mount('/static', StaticFiles(directory=STATIC_DIR), name='static')


@app.get('/', response_class=HTMLResponse)
async def index():
    with open(os.path.join(STATIC_DIR, 'index.html'), encoding='utf-8') as f:
        return f.read()


@app.get('/api/health')
def health():
    with get_db() as db:
        audit_ct = db.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
        ann_ct   = db.execute(
            "SELECT COUNT(*) FROM announcements WHERE active=1"
        ).fetchone()[0]
    return {
        "status":               "ok",
        "service":              "admin",
        "version":              "2.0.0",
        "audit_entries":        audit_ct,
        "active_announcements": ann_ct,
    }

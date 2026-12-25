import os, sys, pytest
from pathlib import Path
from fastapi.testclient import TestClient

@pytest.fixture(autouse=True)
def fresh_db(monkeypatch):
    """Setup fresh ris database for each test"""
    ris_path = str(Path(__file__).parent.parent.parent.parent / "services" / "ris")
    # Per-process path: parallel pytest runs must not share a database.
    test_db = f"/tmp/test_ris_{os.getpid()}.db"

    # Clear cached modules, so that DB_PATH is re-read
    mods_to_remove = [m for m in sys.modules.keys()
                      if m.startswith(('ris_', 'routers'))
                      or m in ('main', 'database', 'bus_consumer', 'sa_token')]
    for mod in mods_to_remove:
        try:
            del sys.modules[mod]
        except KeyError:
            pass

    if ris_path in sys.path:
        sys.path.remove(ris_path)
    sys.path.insert(0, ris_path)

    if os.path.exists(test_db):
        os.remove(test_db)

    os.environ['DBPATH'] = test_db
    os.environ['DB_PATH'] = test_db
    os.environ['ROOT_PATH'] = ''
    os.environ['FHIR_BRIDGE_URL'] = ''
    # An unreachable port, so that failures are instant
    monkeypatch.setenv('REDIS_URL', 'redis://localhost:19999')
    os.environ['POLL_INTERVAL_S'] = '99999'
    # Satisfy startup env guard; DEV_MODE bypasses JWT validation
    os.environ['DEV_MODE'] = 'true'
    os.environ['KEYCLOAK_URL'] = ''
    os.environ['KEYCLOAK_TOKEN_URL'] = 'http://localhost:19999/token'
    os.environ['KEYCLOAK_CLIENT_ID'] = 'test-client'
    os.environ['KEYCLOAK_CLIENT_SECRET'] = 'test-secret'

    from database import init_db
    init_db()

    yield

    if os.path.exists(test_db):
        os.remove(test_db)


@pytest.fixture
def client(fresh_db):
    """Setup FastAPI test client for ris service"""
    from main import app
    return TestClient(app)

@pytest.fixture
def patient(client):
    r = client.post("/api/patients", json={"mrn": "RIS001", "patient_name": "Test Patient"})
    assert r.status_code == 201
    return r.json()

@pytest.fixture
def order(client, patient):
    r = client.post("/api/orders", json={
        "patient_id": patient["id"], "modality": "CT",
        "body_part": "CHEST", "priority": "ROUTINE",
        "requesting_physician": "Dr. Grey"
    })
    assert r.status_code == 201
    return r.json()

"""Pytest fixtures: isolated test database, in-process API and auth tokens."""
import os

os.environ.setdefault("DATABASE_URL", "postgresql://wangxu@127.0.0.1:15432/wangxu_test")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:16379/0")
os.environ.setdefault("PROJECT_ID", "wangxu-test")
os.environ.setdefault("JWT_SECRET", "test-secret-key-at-least-32-characters-long-0001")
os.environ["SEED_DEMO"] = "false"

import fakeredis  # noqa: E402
import pytest  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

import core.readiness as readiness  # noqa: E402
from core.bootstrap import migrate  # noqa: E402
from core.db import transaction  # noqa: E402
from core.passwords import encode_password  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def redis_stub():
    server = fakeredis.FakeStrictRedis()
    readiness.cache = server
    yield server


def _reset(conn):
    conn.execute(
        "DO $$ DECLARE r record; BEGIN "
        "FOR r IN (SELECT tablename FROM pg_tables WHERE schemaname='public' "
        "AND tablename <> 'schema_migrations') LOOP "
        "EXECUTE 'TRUNCATE TABLE public.' || quote_ident(r.tablename) || ' CASCADE'; "
        "END LOOP; END $$;"
    )


@pytest.fixture()
def clean_db():
    with transaction() as conn:
        migrate()
        _reset(conn)
        yield conn


def _seed_base(conn):
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO show_groups(code,programme,gate,starts_at,capacity) VALUES (%s,%s,%s,%s,%s)",
            [("GRP-RED", "Paper bridges exhibition", "GATE-EAST", "2026-12-08T10:00:00+08:00", 6),
             ("GRP-BLUE", "Instrument collection", "GATE-WEST", "2026-12-08T11:00:00+08:00", 4)],
        )
        cur.executemany(
            "INSERT INTO attendees(code,show_group,name,origin,contact_suffix,escort) VALUES(%s,%s,%s,%s,%s,%s)",
            [
                ("VIS-ORI", "GRP-RED", "Yu Chao", "Ninth Studio", "0437", None),
                ("VIS-ESC", "GRP-RED", "Xu Nie", "North Studio", "7856", None),
                ("VIS-A1", "GRP-RED", "Li Ma", "Ninth Studio", "0437", None),
                ("VIS-A2", "GRP-RED", "Li Mao", "Ninth Studio", "0437", None),
                ("VIS-UNI", "GRP-RED", "Shen Wei", "East Studio", "9021", None),
                ("VIS-OUT", "GRP-BLUE", "Li Ma", "Ninth Studio", "0437", None),
            ],
        )
        cur.executemany(
            "INSERT INTO admission_passes(code,show_group,holder) VALUES(%s,%s,%s)",
            [("PASS-R1", "GRP-RED", "VIS-ORI"), ("PASS-R2", "GRP-RED", "VIS-ESC")],
        )
        corpus = []
        for index in range(40):
            truth = index < 20
            flags = (index % 8 != 0, index % 7 != 0, index % 6 != 0) if truth else (
                index % 7 == 0, index % 6 == 0, index % 8 == 0,
            )
            corpus.append((f"PAIR-{index:02}", *flags, truth))
        cur.executemany(
            "INSERT INTO linkage_history(code,name_agrees,origin_agrees,contact_agrees,same_person) "
            "VALUES (%s,%s,%s,%s,%s)", corpus,
        )
        for role, password in (("admin", "admin-pw"), ("operator", "operator-pw"), ("viewer", "viewer-pw")):
            cur.execute("INSERT INTO users(username,password,role) VALUES (%s,%s,%s)",
                        (role, encode_password(password), role))
        cur.execute(
            "INSERT INTO relinquishments(pass,holder,handover_code,witnessed_by) VALUES (%s,%s,%s,%s)",
            ("PASS-R1", "VIS-ORI", "SIGNED-G17", "operator"),
        )


@pytest.fixture()
def seeded(clean_db):
    clean_db.connection.commit()
    with transaction() as conn:
        _seed_base(conn)
        conn.connection.commit()
    yield


def _run_jobs():
    from domain.tasks import run
    with transaction() as conn:
        while True:
            job = conn.execute(
                "SELECT id, kind, payload FROM jobs WHERE status='queued' "
                "ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED"
            ).fetchone()
            if job is None:
                break
            with conn.transaction():
                output = run(conn, job["kind"], job["payload"])
                conn.execute(
                    "UPDATE jobs SET status='succeeded', result=%s, completed_at=now() WHERE id=%s",
                    (Jsonb(output), job["id"]),
                )


@pytest.fixture()
def client(seeded):
    from fastapi.testclient import TestClient
    from main import app

    with TestClient(app) as test_client:
        test_client.run_jobs = _run_jobs
        yield test_client


def login(client, username, password):
    resp = client.post("/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture()
def auth(client):
    return {
        role: login(client, role, f"{role}-pw")
        for role in ("admin", "operator", "viewer")
    }

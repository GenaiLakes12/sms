import os

from tests.helpers import TOPIC_ARN

# Settings for tests; docker-compose.test.yml sets the database URLs.
os.environ.setdefault("API_KEY", "test-api-key-0123456789")
os.environ.setdefault("SMS_PROVIDER", "console")
os.environ.setdefault("WHATSAPP_PROVIDER", "console")
os.environ.setdefault("SNS_ALLOWED_TOPIC_ARNS", TOPIC_ARN)
os.environ.setdefault("META_APP_SECRET", "test-app-secret")
os.environ.setdefault("META_WEBHOOK_VERIFY_TOKEN", "test-verify-token")

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from pymongo.errors import PyMongoError  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402

from app import sns  # noqa: E402
from tests.helpers import make_key_and_certificate  # noqa: E402

API_KEY = os.environ["API_KEY"]


@pytest.fixture(scope="session")
def signing_key():
    """Key whose certificate the SNS verifier "downloads" during tests."""
    key, certificate = make_key_and_certificate()
    original = sns._fetch_certificate
    sns._fetch_certificate = lambda url: certificate
    yield key
    sns._fetch_certificate = original


@pytest.fixture(scope="session")
def database():
    from app.db import get_engine

    engine = get_engine()
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except OperationalError:
        pytest.skip("PostgreSQL is not reachable (run tests with docker-compose.test.yml)")
    if not (engine.url.database or "").endswith("_test"):
        pytest.exit("refusing to run against a database whose name does not end in _test", returncode=2)

    config = Config("alembic.ini")
    command.downgrade(config, "base")  # also exercises the downgrade path
    command.upgrade(config, "head")
    return engine


@pytest.fixture(scope="session")
def mongo_db():
    # Own client: the app closes its client when a TestClient shuts down.
    from pymongo import MongoClient

    from app.config import get_settings

    settings = get_settings()
    client = MongoClient(settings.mongo_uri, serverSelectionTimeoutMS=3000, tz_aware=True)
    try:
        client.admin.command("ping")
    except PyMongoError:
        pytest.skip("MongoDB is not reachable (run tests with docker-compose.test.yml)")
    if not settings.mongo_db.endswith("_test"):
        pytest.exit("refusing to run against a MongoDB database whose name does not end in _test", returncode=2)
    yield client[settings.mongo_db]
    client.close()


@pytest.fixture
def clean_state(database, mongo_db):
    with database.begin() as connection:
        connection.execute(text("TRUNCATE messages"))
    for name in mongo_db.list_collection_names():
        mongo_db[name].delete_many({})


@pytest.fixture
def client(clean_state):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        test_client.headers["X-API-Key"] = API_KEY
        yield test_client


@pytest.fixture
def session_factory(clean_state):
    from app.db import get_sessionmaker

    return get_sessionmaker()


@pytest.fixture
def event_log(mongo_db):
    from app.mongo import EventLog

    return EventLog(mongo_db)

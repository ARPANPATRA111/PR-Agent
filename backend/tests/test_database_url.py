import pytest
from sqlalchemy import create_engine

from config import normalize_database_url


@pytest.mark.parametrize(
    "raw",
    [
        "postgresql://user:pw@db.example.test:5432/app",
        "postgres://user:pw@db.example.test:5432/app",
        "  postgresql://user:pw@db.example.test:5432/app\n",
    ],
)
def test_bare_postgres_urls_pin_psycopg2(raw):
    normalized = normalize_database_url(raw)
    assert normalized == "postgresql+psycopg2://user:pw@db.example.test:5432/app"
    # Building the engine imports the DBAPI; a bare URL on SQLAlchemy 2.1
    # would try psycopg 3, which is not installed in the image.
    engine = create_engine(normalized)
    assert engine.dialect.driver == "psycopg2"


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg2://user:pw@host/app",
        "sqlite:///./data/app.db",
        "sqlite:///:memory:",
    ],
)
def test_explicit_and_sqlite_urls_are_unchanged(url):
    assert normalize_database_url(url) == url

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from questions.db_models_postgres import Base, User

# This module drops every table when it finishes, so it never falls back to DATABASE_URL.
TEST_DATABASE_URL = os.getenv("TEST_POSTGRES_URL", "")
if not TEST_DATABASE_URL:
    pytest.skip("set TEST_POSTGRES_URL to a throwaway database", allow_module_level=True)
if "test" not in (make_url(TEST_DATABASE_URL).database or ""):
    pytest.fail("TEST_POSTGRES_URL must name a database containing 'test'", pytrace=False)

engine = create_engine(TEST_DATABASE_URL)
SessionLocal = sessionmaker(bind=engine)


@pytest.fixture(scope="module")
def setup_db():
    Base.metadata.create_all(engine)
    yield
    Base.metadata.drop_all(engine)


def test_postgres_connection(setup_db):
    with engine.connect() as conn:
        result = conn.execute(text("SELECT 1")).scalar()
        assert result == 1


def test_user_crud(setup_db):
    import uuid

    session = SessionLocal()

    # Use a unique email to avoid conflicts
    unique_email = f"test_{uuid.uuid4().hex[:8]}@example.com"
    user_id = f"test_user_{uuid.uuid4().hex[:8]}"

    user = User(id=user_id, email=unique_email, secret="s", password_hash="h")
    session.add(user)
    session.commit()
    fetched = session.query(User).filter_by(id=user_id).first()
    assert fetched is not None
    assert fetched.email == unique_email
    session.delete(fetched)
    session.commit()
    session.close()

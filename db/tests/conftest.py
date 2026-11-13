"""Pytest configuration and fixtures for database tests."""

import os
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

@pytest.fixture(scope="session")
def engine():
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        pytest.fail("DATABASE_URL environment variable is required")
    return create_engine(db_url)

@pytest.fixture
def db_session(engine):
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()

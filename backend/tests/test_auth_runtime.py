"""Runtime ownership checks: lazy engines only, never live database connections."""

import asyncio
from dataclasses import FrozenInstanceError
import traceback

import pytest
from sqlalchemy import Engine

from saraswati_api.auth import runtime as rt
from saraswati_api.auth.config import AuthConfigurationError, AuthSettings
from saraswati_api.auth.database import (
    AuthDatabaseConfigurationError,
    AuthDatabaseError,
    create_auth_engine,
    create_auth_session_factory,
)

DSN = "postgresql+psycopg://runtime_test:public_test@localhost:5432/runtime_test"
CANARY = "PRIVATE_RUNTIME_BACKEND_CANARY"


@pytest.fixture
def engine():
    value = create_auth_engine({"DATABASE_URL": DSN})
    dispose = value.dispose
    try:
        yield value
    finally:
        dispose()


def run(coro):
    return asyncio.run(coro)


def assert_redacted(error, message):
    assert str(error) == message
    assert CANARY not in "".join(traceback.format_exception(error))
    assert error.__suppress_context__


def throwing(*args, **kwargs):
    raise RuntimeError(CANARY)


def test_injected_runtime_is_lazy_frozen_and_caller_owned(engine, monkeypatch):
    factory = create_auth_session_factory(engine)
    monkeypatch.setattr(Engine, "connect", throwing)
    monkeypatch.setattr(rt, "create_auth_engine", throwing)
    monkeypatch.setattr(rt, "load_auth_settings", throwing)
    monkeypatch.setattr(engine, "dispose", throwing)
    settings = AuthSettings()

    async def exercise():
        async with rt.auth_runtime_context(session_factory=factory, settings=settings) as runtime:
            assert runtime.session_factory is factory
            assert runtime.settings is settings
            assert runtime.service is runtime.service
            assert repr(runtime) == "AuthRuntime()"
            with pytest.raises(FrozenInstanceError):
                runtime.settings = settings

    try:
        run(exercise())
    finally:
        monkeypatch.undo()


def test_context_creation_does_not_read_environment_or_construct_resources(monkeypatch):
    monkeypatch.setattr(rt, "load_auth_settings", throwing)
    monkeypatch.setattr(rt, "create_auth_engine", throwing)
    context = rt.auth_runtime_context()
    assert context is not None


def test_owned_engine_constructed_on_entry_disposed_once(engine, monkeypatch):
    events = []
    monkeypatch.setattr(Engine, "connect", throwing)
    monkeypatch.setattr(rt, "load_auth_settings", lambda: events.append("settings") or AuthSettings())
    monkeypatch.setattr(rt, "create_auth_engine", lambda: events.append("engine") or engine)
    monkeypatch.setattr(engine, "dispose", lambda: events.append("dispose"))
    context = rt.auth_runtime_context()
    assert events == []

    async def exercise():
        async with context as runtime:
            assert isinstance(runtime, rt.AuthRuntime)
            assert events == ["settings", "engine"]
        assert events == ["settings", "engine", "dispose"]

    run(exercise())


@pytest.mark.parametrize("failure", [RuntimeError(CANARY), KeyboardInterrupt(CANARY)])
@pytest.mark.parametrize("owned", [True, False])
def test_caller_exception_identity_and_resource_ownership(engine, monkeypatch, failure, owned):
    disposed = []
    monkeypatch.setattr(engine, "dispose", lambda: disposed.append(True))
    monkeypatch.setattr(rt, "create_auth_engine", lambda: engine)
    kwargs = {"settings": AuthSettings()}
    if not owned:
        kwargs["session_factory"] = create_auth_session_factory(engine)

    async def exercise():
        with pytest.raises(type(failure)) as caught:
            async with rt.auth_runtime_context(**kwargs):
                raise failure
        assert caught.value is failure

    run(exercise())
    assert disposed == ([True] if owned else [])


@pytest.mark.parametrize("stage", ["factory", "service"])
@pytest.mark.parametrize("failure", [RuntimeError(CANARY), KeyboardInterrupt(CANARY)])
def test_setup_failure_disposes_owned_engine_once(engine, monkeypatch, stage, failure):
    disposed = []
    monkeypatch.setattr(rt, "create_auth_engine", lambda: engine)
    monkeypatch.setattr(engine, "dispose", lambda: disposed.append(True))

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(rt, "create_auth_session_factory" if stage == "factory" else "AuthService", fail)

    async def exercise():
        expected = AuthDatabaseError if isinstance(failure, Exception) else KeyboardInterrupt
        with pytest.raises(expected) as caught:
            async with rt.auth_runtime_context(settings=AuthSettings()):
                pytest.fail("Setup failure must not yield")
        if isinstance(failure, Exception):
            assert_redacted(caught.value, "Authentication database unavailable")
        else:
            assert caught.value is failure

    run(exercise())
    assert disposed == [True]


@pytest.mark.parametrize("failure", [RuntimeError(CANARY), AuthConfigurationError(CANARY)])
def test_settings_loader_failure_is_redacted(monkeypatch, failure):
    def fail():
        raise failure

    monkeypatch.setattr(rt, "load_auth_settings", fail)
    monkeypatch.setattr(rt, "create_auth_engine", throwing)

    async def exercise():
        expected = AuthConfigurationError if isinstance(failure, AuthConfigurationError) else AuthDatabaseError
        with pytest.raises(expected) as caught:
            async with rt.auth_runtime_context():
                pytest.fail("Setup failure must not yield")
        message = "Invalid authentication configuration" if expected is AuthConfigurationError else "Authentication database unavailable"
        assert_redacted(caught.value, message)

    run(exercise())


def test_missing_dsn_fails_at_entry_without_connecting(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(Engine, "connect", throwing)

    async def exercise():
        with pytest.raises(AuthDatabaseConfigurationError) as caught:
            async with rt.auth_runtime_context(settings=AuthSettings()):
                pytest.fail("Missing configuration must not yield")
        assert_redacted(caught.value, "Invalid authentication database configuration")

    run(exercise())


@pytest.mark.parametrize("settings", [False, {}, "PRIVATE_SETTINGS_CANARY"])
def test_invalid_settings_rejected_before_engine_creation(monkeypatch, settings):
    monkeypatch.setattr(rt, "create_auth_engine", throwing)

    async def exercise():
        with pytest.raises(AuthConfigurationError) as caught:
            async with rt.auth_runtime_context(settings=settings):
                pytest.fail("Invalid settings must not yield")
        assert_redacted(caught.value, "Invalid authentication configuration")

    run(exercise())


@pytest.mark.parametrize("factory", [False, {}, "PRIVATE_FACTORY_CANARY"])
def test_invalid_factory_is_constant_and_not_disposed(monkeypatch, factory):
    monkeypatch.setattr(rt, "create_auth_engine", throwing)

    async def exercise():
        with pytest.raises(AuthDatabaseError) as caught:
            async with rt.auth_runtime_context(session_factory=factory, settings=AuthSettings()):
                pytest.fail("Invalid factory must not yield")
        assert_redacted(caught.value, "Authentication database unavailable")

    run(exercise())


def test_cleanup_failure_is_redacted_and_attempted_once(engine, monkeypatch):
    attempts = []
    monkeypatch.setattr(rt, "create_auth_engine", lambda: engine)

    def fail_dispose():
        attempts.append(True)
        raise RuntimeError(CANARY)

    monkeypatch.setattr(engine, "dispose", fail_dispose)

    async def exercise():
        with pytest.raises(AuthDatabaseError) as caught:
            async with rt.auth_runtime_context(settings=AuthSettings()):
                pass
        assert_redacted(caught.value, "Authentication database unavailable")

    run(exercise())
    assert attempts == [True]
    monkeypatch.undo()

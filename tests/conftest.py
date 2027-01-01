"""Suite-wide isolation from the ambient environment.

The roost itself exports ROOST_TOKEN (its operator key) into every bird's shell, and
`ServerConfig.resolved_token()` falls back to that env var, so `AuthManager.operator_key()`
is truthy in the test process.  Tests that exercise first-login self-enrolment then take
the "operator key configured, no bootstrap secret" path and refuse to enrol ("Login
failed (wrong name or password)").  Clear the operator-key env vars for every test so the
suite behaves the same on a developer laptop and inside a bird sandbox; individual tests
that want a key set it explicitly (via cfg.server.token or monkeypatch).
"""

from __future__ import annotations

import pytest

_OPERATOR_KEY_ENV_VARS = ("ROOST_TOKEN", "ROOST_OPERATOR_KEY", "ROOST_BOOTSTRAP_SECRET")


@pytest.fixture(autouse=True)
def _clear_ambient_operator_key(monkeypatch):
    for var in _OPERATOR_KEY_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

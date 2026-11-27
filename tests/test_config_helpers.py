from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import unittest.mock

from conftest import snapshot_sys_modules, restore_sys_modules

# Mock gateway modules before importing adapter. The eviction matters: pytest
# imports every test file into ONE process, and files imported earlier leave
# their adapter copy (built against whatever fakes were installed at that
# moment) cached in sys.modules. Evicting adapter + our fake targets here means
# THIS file always gets a fresh adapter built against the fakes below, no
# matter what ran before it (order-independence).
_MODULES_SNAPSHOT = snapshot_sys_modules()
for key in list(sys.modules.keys()):
    if key == "adapter" or key.startswith("adapter.") or key.startswith("gateway") \
            or key == "tools" or key.startswith("tools."):
        del sys.modules[key]

for m in ["gateway", "gateway.config", "gateway.platforms", "gateway.platforms.base",
          "gateway.platforms.models", "gateway.util", "tools", "tools.clarify_gateway"]:
    sys.modules[m] = unittest.mock.MagicMock()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import adapter  # noqa: E402

# Fakes are baked into this module's ``adapter``; restore the real modules
# for later-imported test files.
restore_sys_modules(_MODULES_SNAPSHOT)


@pytest.fixture(autouse=True)
def _cleanup_adapter_module():
    """Remove adapter from sys.modules after each test to prevent caching a broken version."""
    yield
    for key in list(sys.modules.keys()):
        if key == "adapter" or key.startswith("adapter."):
            del sys.modules[key]


class Config:
    def __init__(self, extra=None):
        self.extra = extra or {}


def test_parse_muc_rooms_with_optional_nick():
    rooms = adapter._parse_muc_rooms("a@conference.example/herm,b@muc.example", "bot")
    assert [(r.room, r.nick) for r in rooms] == [
        ("a@conference.example", "herm"),
        ("b@muc.example", "bot"),
    ]


def test_apply_yaml_config_seeds_extra_and_env(monkeypatch):
    env_names = ["XMPP_JID", "XMPP_PASSWORD", "XMPP_ALLOWED_USERS", "XMPP_HOME_CHANNEL"]
    for name in env_names:
        monkeypatch.delenv(name, raising=False)
    extra = adapter._apply_yaml_config({}, {
        "jid": "bot@example.org",
        "password": "secret",
        "allowed_users": ["sam@example.org", "mom@example.org"],
        "home_channel": "sam@example.org",
    })
    assert extra["jid"] == "bot@example.org"
    assert os.environ["XMPP_JID"] == "bot@example.org"
    assert os.environ["XMPP_ALLOWED_USERS"] == "sam@example.org,mom@example.org"
    assert os.environ["XMPP_HOME_CHANNEL"] == "sam@example.org"
    # _apply_yaml_config sets these via raw os.environ[...] = ..., which
    # monkeypatch's own teardown does not know to revert (it only reverts
    # changes made through monkeypatch itself) — clean up explicitly so
    # these don't leak into other tests in the same process.
    for name in env_names:
        monkeypatch.delenv(name, raising=False)


def test_validate_config_accepts_extra_without_env(monkeypatch, tmp_path):
    monkeypatch.delenv("XMPP_JID", raising=False)
    monkeypatch.delenv("XMPP_PASSWORD", raising=False)
    # The credential probe may read the profile's secret scope (cron-preflight
    # support), so isolate from any developer-machine ~/.hermes/.env: this test
    # asserts config-extra-ONLY behaviour with no other credential source present.
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert adapter.validate_config(Config({"jid": "bot@example.org", "password": "pw"}))
    assert not adapter.validate_config(Config({"jid": "bot@example.org"}))


# --- profile secret-scope peek (cron delivery preflight support) -----------


def _install_fake_secret_scope(monkeypatch, mapping, calls=None):
    """Install a fake ``agent.secret_scope`` host seam for the preflight tests.

    The plugin must ask Hermes for the profile's secrets, never open ``.env``
    itself, so these tests return a distinctive mapping and assert it wins over
    whatever the file on disk says.
    """
    import types

    agent_pkg = types.ModuleType("agent")
    agent_pkg.__path__ = []  # make it a package for the submodule import
    scope = types.ModuleType("agent.secret_scope")

    def build_profile_secret_scope(home):
        if calls is not None:
            calls.append(home)
        return dict(mapping)

    scope.build_profile_secret_scope = build_profile_secret_scope
    scope.load_env_file = lambda path: dict(mapping)
    monkeypatch.setitem(sys.modules, "agent", agent_pkg)
    monkeypatch.setitem(sys.modules, "agent.secret_scope", scope)


def test_secret_peek_uses_host_secret_scope_without_export(monkeypatch, tmp_path):
    """The cron preflight runs before its dotenv pass: the peek must find
    XMPP credentials through Hermes's secret-scope route WITHOUT exporting them."""
    monkeypatch.delenv("XMPP_JID", raising=False)
    monkeypatch.delenv("XMPP_PASSWORD", raising=False)
    # Different values on disk prove the plugin is not parsing the file itself.
    (tmp_path / ".env").write_text("XMPP_JID=file@example.org\nXMPP_PASSWORD=file-pw\n")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    calls = []
    _install_fake_secret_scope(
        monkeypatch,
        {"XMPP_JID": "scope@example.org", "XMPP_PASSWORD": "scope-pw"},
        calls,
    )
    assert adapter._secret_peek("XMPP_JID") == "scope@example.org"
    assert adapter._secret_peek("XMPP_PASSWORD") == "scope-pw"
    assert calls and calls[0] == tmp_path
    # non-mutating: nothing leaked into the process environment
    assert "XMPP_JID" not in os.environ
    assert "XMPP_PASSWORD" not in os.environ
    # and the probe verdicts work with zero process env
    assert adapter.validate_config(Config({})) is True
    assert adapter.is_connected(Config({})) is True


def test_secret_peek_env_vars_win(monkeypatch, tmp_path):
    monkeypatch.setenv("XMPP_JID", "env-wins@example.org")
    monkeypatch.setenv("XMPP_PASSWORD", "env-pw")
    (tmp_path / ".env").write_text("XMPP_JID=file@example.org\nXMPP_PASSWORD=file-pw\n")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _install_fake_secret_scope(
        monkeypatch,
        {"XMPP_JID": "file@example.org", "XMPP_PASSWORD": "file-pw"},
    )
    jid, pw = adapter._xmpp_credentials(Config({}))
    assert (jid, pw) == ("env-wins@example.org", "env-pw")


def test_secret_peek_without_host_seam_is_false(monkeypatch, tmp_path):
    monkeypatch.delenv("XMPP_JID", raising=False)
    monkeypatch.delenv("XMPP_PASSWORD", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))  # no .env written
    # No agent.secret_scope on a standalone checkout: fail closed, never read
    # the file directly.
    monkeypatch.setitem(sys.modules, "agent", None)
    monkeypatch.setitem(sys.modules, "agent.secret_scope", None)
    assert adapter._secret_peek("XMPP_JID") == ""
    assert adapter.validate_config(Config({})) is False
    assert adapter.is_connected(Config({})) is False


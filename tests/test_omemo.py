"""Tests for OMEMO encryption support."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

adapter = pytest.importorskip("adapter")


# ------------------------------------------------------------------
# _StorageImpl
# ------------------------------------------------------------------

class TestStorageImpl:
    def test_json_roundtrip(self, tmp_path: Path) -> None:
        path = tmp_path / "omemo.json"
        store = adapter._StorageImpl(path)

        # pylint: disable=protected-access
        assert store._data == {}

        # store a dict value
        value = {"identity_key": "foobar", "device_id": 123}
        # _store is async
        import asyncio

        asyncio.run(store._store("device_info", value))
        assert store._data["device_info"] == value

        # verify it persisted to disk
        with open(path, encoding="utf-8") as f:
            disk = json.load(f)
        assert disk["device_info"] == value

    def test_delete_removes_key(self, tmp_path: Path) -> None:
        path = tmp_path / "omemo.json"
        store = adapter._StorageImpl(path)
        store._data["to_delete"] = "gone"
        # create the file
        store._save()  # type: ignore[attr-defined]

        import asyncio

        asyncio.run(store._delete("to_delete"))
        assert "to_delete" not in store._data
        with open(path, encoding="utf-8") as f:
            assert "to_delete" not in json.load(f)

    def test_load_returns_just_or_nothing(self, tmp_path: Path) -> None:
        path = tmp_path / "omemo.json"
        store = adapter._StorageImpl(path)
        store._data["present"] = "value"

        import asyncio

        just = asyncio.run(store._load("present"))
        nothing = asyncio.run(store._load("missing"))

        # slixmpp-omemo uses a Maybe monad: "Maybe" is the module,
        # "Just" and "Nothing" are inside it.
        assert just is not nothing  # different containers


# ------------------------------------------------------------------
# Config helpers
# ------------------------------------------------------------------

class Config:
    def __init__(self, extra=None):
        self.extra = extra or {}


def test_apply_yaml_config_seeds_omemo(monkeypatch):
    for name in ["XMPP_JID", "XMPP_PASSWORD", "XMPP_OMEMO_ENABLED", "XMPP_OMEMO_STORAGE_PATH"]:
        monkeypatch.delenv(name, raising=False)

    extra = adapter._apply_yaml_config(
        {},
        {
            "jid": "bot@example.org",
            "password": "secret",
            "omemo_enabled": True,
            "omemo_storage_path": "/tmp/omemo_store.json",
        },
    )

    assert extra["omemo"] == {
        "enabled": True,
        "storage_path": "/tmp/omemo_store.json",
    }
    assert os.environ["XMPP_JID"] == "bot@example.org"
    # omemo env vars are optional and not auto-exported by _apply_yaml_config,
    # but the adapter install flow does set them. This test verifies extra dict shape.


# ------------------------------------------------------------------
# Plugin registration shape — OMEMO fields are not part of the core
# register_platform() kwargs (they live in plugin.yaml as optional_env).
# They surface through _apply_yaml_config into the extra dict.
# ------------------------------------------------------------------


def test_omemo_values_surface_in_extra():
    """The _apply_yaml_config helper wires omemo_enabled and
    omemo_storage_path into the extra dict under the 'omemo' key."""
    extra = adapter._apply_yaml_config(
        {},
        {
            "jid": "bot@example.org",
            "password": "secret",
            "omemo_enabled": True,
            "omemo_storage_path": "/tmp/omemo.json",
        },
    )
    assert extra.get("omemo") == {"enabled": True, "storage_path": "/tmp/omemo.json"}


# ------------------------------------------------------------------
# omemo_enabled truthiness parsing (issue #5: XMPP_OMEMO_ENABLED=False was
# silently ignored because `bool("False")` is True for any non-empty string —
# fixed by routing every source (env var, extra["omemo_enabled"],
# extra["omemo"]["enabled"]) through _truthy()).
# ------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("False", False),
        ("false", False),
        ("FALSE", False),
        ("0", False),
        ("no", False),
        ("off", False),
        ("", False),
        ("True", True),
        ("true", True),
        ("1", True),
        ("yes", True),
        ("on", True),
    ],
)
def test_omemo_enabled_env_var_string_truthiness(monkeypatch, raw, expected):
    monkeypatch.setenv("XMPP_JID", "bot@example.org")
    monkeypatch.setenv("XMPP_PASSWORD", "secret")
    monkeypatch.setenv("XMPP_OMEMO_ENABLED", raw)
    a = adapter.XmppAdapter(Config())
    assert a._omemo_enabled is expected


@pytest.mark.parametrize("raw,expected", [("False", False), ("True", True), ("0", False), ("1", True)])
def test_omemo_enabled_extra_omemo_enabled_key_truthiness(monkeypatch, raw, expected):
    monkeypatch.delenv("XMPP_OMEMO_ENABLED", raising=False)
    a = adapter.XmppAdapter(Config(extra={
        "jid": "bot@example.org",
        "password": "secret",
        "omemo_enabled": raw,
    }))
    assert a._omemo_enabled is expected


@pytest.mark.parametrize("raw,expected", [("False", False), ("True", True), (False, False), (True, True)])
def test_omemo_enabled_nested_omemo_dict_truthiness(monkeypatch, raw, expected):
    monkeypatch.delenv("XMPP_OMEMO_ENABLED", raising=False)
    a = adapter.XmppAdapter(Config(extra={
        "jid": "bot@example.org",
        "password": "secret",
        "omemo": {"enabled": raw},
    }))
    assert a._omemo_enabled is expected


def test_omemo_disabled_env_var_means_no_plugin_registration(monkeypatch):
    """End-to-end guard for issue #5: with OMEMO disabled, connect() must never
    register xep_0384 — otherwise encryption could still kick in despite the
    operator explicitly opting out."""
    monkeypatch.setenv("XMPP_JID", "bot@example.org")
    monkeypatch.setenv("XMPP_PASSWORD", "secret")
    monkeypatch.setenv("XMPP_OMEMO_ENABLED", "False")
    a = adapter.XmppAdapter(Config())
    assert a._omemo_enabled is False

    # Simulate the plugin-registration branch in connect() directly rather
    # than standing up a real slixmpp client: it's gated purely on
    # _omemo_enabled, so this reproduces the exact condition connect() checks.
    would_register_omemo = a._omemo_enabled and adapter.SLIXMPP_OMEMO_AVAILABLE
    assert would_register_omemo is False


# ------------------------------------------------------------------
# Session-manager recovery
# ------------------------------------------------------------------


def test_omemo_session_manager_resets_failed_init_task():
    if not adapter.SLIXMPP_OMEMO_AVAILABLE:
        pytest.skip("slixmpp-omemo not available")

    plugin = adapter._XEP_0384Impl.__new__(adapter._XEP_0384Impl)
    failed = MagicMock()
    failed.done.return_value = True
    setattr(plugin, "_XEP_0384__session_manager_task", failed)
    setattr(plugin, "_XEP_0384__session_manager", "poisoned")

    plugin._reset_failed_session_manager()

    assert getattr(plugin, "_XEP_0384__session_manager_task") is None
    assert getattr(plugin, "_XEP_0384__session_manager") is None


@pytest.mark.asyncio
async def test_omemo_session_manager_falls_back_to_oldmemo_for_twomemo_failure(monkeypatch):
    if not adapter.SLIXMPP_OMEMO_AVAILABLE:
        pytest.skip("slixmpp-omemo not available")

    plugin = adapter._XEP_0384Impl.__new__(adapter._XEP_0384Impl)
    plugin.xmpp = MagicMock()
    plugin.xmpp.event = MagicMock()
    plugin._create_oldmemo_only_session_manager = AsyncMock(return_value="legacy-manager")

    async def boom(_self):
        raise RuntimeError("Device list download failed for alice@example.org under namespace urn:xmpp:omemo:2")

    monkeypatch.setattr(adapter.XEP_0384, "get_session_manager", boom, raising=False)

    manager = await plugin.get_session_manager()

    assert manager == "legacy-manager"
    assert getattr(plugin, "_XEP_0384__session_manager") == "legacy-manager"
    plugin.xmpp.event.assert_called_once_with("omemo_initialized")


def test_max_message_length_surfaces_in_extra():
    extra = adapter._apply_yaml_config(
        {},
        {
            "jid": "bot@example.org",
            "password": "secret",
            "max_message_length": 4000,
        },
    )
    assert extra.get("max_message_length") == 4000


# ------------------------------------------------------------------
# OMEMO long-message chunking — _send_encrypted splits before encrypt
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_encrypted_splits_long_message():
    """_send_encrypted should chunk the body and encrypt each chunk separately."""
    from unittest.mock import AsyncMock, MagicMock

    a = adapter.XmppAdapter(MagicMock())
    a.client = MagicMock()  # non-None so the guard passes
    a.MAX_MESSAGE_LENGTH = 40

    a._send_encrypted_one = AsyncMock(
        return_value=adapter.SendResult(success=True, message_id="enc")
    )

    body = ("word " * 60).strip()  # well over 40 chars
    result = await a._send_encrypted("user@example.org", body)

    assert result.success is True
    # More than one encrypted stanza was produced.
    assert a._send_encrypted_one.await_count > 1
    # Every encrypted chunk respected the limit.
    for call in a._send_encrypted_one.await_args_list:
        chunk = call.args[1]
        assert len(chunk) <= a.MAX_MESSAGE_LENGTH


@pytest.mark.asyncio
async def test_send_encrypted_short_message_single_chunk():
    from unittest.mock import AsyncMock, MagicMock

    a = adapter.XmppAdapter(MagicMock())
    a.client = MagicMock()
    a._send_encrypted_one = AsyncMock(
        return_value=adapter.SendResult(success=True, message_id="enc")
    )
    result = await a._send_encrypted("user@example.org", "short and sweet")
    assert result.success is True
    assert a._send_encrypted_one.await_count == 1


# ------------------------------------------------------------------
# Fail closed: an OMEMO send that cannot be encrypted is withheld, never
# downgraded to plaintext unless the operator opts in.
# ------------------------------------------------------------------


class _Stanza(dict):
    """Minimal slixmpp stanza stand-in: item access, id, send()."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.sent = False
        self.xml = MagicMock()

    def send(self):
        self.sent = True

    def set_from(self, _jid):
        return None


class _FakeClient:
    def __init__(self, encrypt=None):
        self.boundjid = "bot@example.org/phone"
        self.sent_stanzas = []
        self.plain_bodies = []
        self.corrections = []
        self._plugins = {
            "xep_0308": MagicMock(build_correction=self._build_correction),
        }
        self._encrypt = encrypt

    def _build_correction(self, **kwargs):
        stanza = _Stanza(**kwargs)
        self.corrections.append(stanza)
        return stanza

    def make_message(self, **kwargs):
        stanza = _Stanza(**kwargs)
        self.sent_stanzas.append(stanza)
        return stanza

    def send_message(self, **kwargs):
        self.plain_bodies.append(kwargs.get("mbody"))
        stanza = _Stanza(**kwargs)
        self.sent_stanzas.append(stanza)
        return stanza

    def __getitem__(self, name):
        if name == "xep_0384" and self._encrypt is not None:
            return self._encrypt
        if name in self._plugins:
            return self._plugins[name]
        raise KeyError(name)


def _omemo_adapter(**extra):
    a = adapter.XmppAdapter(Config(extra={"jid": "bot@example.org", "password": "secret", **extra}))
    a._registered_plugins = {"xep_0384"}
    return a


@pytest.mark.asyncio
async def test_omemo_failure_withholds_the_message(monkeypatch):
    """A failed encryption must not put the body on the wire in plaintext."""
    monkeypatch.setattr(adapter, "SLIXMPP_OMEMO_AVAILABLE", True)
    a = _omemo_adapter()
    a.client = _FakeClient()

    async def boom(chat_id, content):
        raise adapter.OmemoEncryptionError("NoEligibleDevices")

    a._send_encrypted = boom

    result = await a.send("user@example.org", "the secret plan")

    assert result.success is False
    assert "not sent" in result.error
    assert result.retryable is False
    assert result.raw_response == {"omemo_failure": True}
    # No message body reached the client — only the short failure notice.
    assert a.client.plain_bodies == []
    assert [s.get("mbody") for s in a.client.sent_stanzas] == [adapter._OMEMO_FAILURE_NOTICE]
    assert all("secret plan" not in str(s) for s in a.client.sent_stanzas)


@pytest.mark.asyncio
async def test_omemo_failure_notice_is_rate_limited(monkeypatch):
    monkeypatch.setattr(adapter, "SLIXMPP_OMEMO_AVAILABLE", True)
    a = _omemo_adapter()
    a.client = _FakeClient()

    async def boom(chat_id, content):
        raise adapter.OmemoEncryptionError("NoEligibleDevices")

    a._send_encrypted = boom

    await a.send("user@example.org", "one")
    await a.send("user@example.org", "two")

    assert len(a.client.sent_stanzas) == 1  # one notice, not one per attempt


@pytest.mark.asyncio
async def test_plaintext_fallback_is_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(adapter, "SLIXMPP_OMEMO_AVAILABLE", True)
    a = _omemo_adapter(omemo={"allow_plaintext_fallback": True})
    a.client = _FakeClient()

    async def boom(chat_id, content):
        raise adapter.OmemoEncryptionError("NoEligibleDevices")

    a._send_encrypted = boom

    result = await a.send("user@example.org", "the secret plan")

    assert result.success is True
    assert [s.get("mbody") for s in a.client.sent_stanzas] == ["the secret plan"]


@pytest.mark.asyncio
async def test_send_encrypted_one_raises_when_no_ciphertext(monkeypatch):
    monkeypatch.setattr(adapter, "SLIXMPP_OMEMO_AVAILABLE", True)
    a = _omemo_adapter()
    plugin = MagicMock()

    async def no_ciphertext(stanza, recipients):
        return None, {}

    plugin.encrypt_message = no_ciphertext
    plugin.refresh_device_lists = AsyncMock()
    a.client = _FakeClient(encrypt=plugin)

    with pytest.raises(adapter.OmemoEncryptionError):
        await a._send_encrypted_one("user@example.org", "the secret plan")

    assert a.client.plain_bodies == []


@pytest.mark.asyncio
async def test_attachment_never_takes_the_plaintext_fallback(monkeypatch):
    """A file link sent in the clear hands the server the key along with the bytes.

    ``omemo.allow_plaintext_fallback`` is a deliberate opt-in for text, but an
    ``aesgcm://`` link is not text: falling back means uploading ciphertext and
    then announcing the decryption key in the clear.
    """
    monkeypatch.setattr(adapter, "SLIXMPP_OMEMO_AVAILABLE", True)
    a = _omemo_adapter(omemo={"allow_plaintext_fallback": True})
    plugin = MagicMock()

    async def no_ciphertext(stanza, recipients):
        return None, {}

    plugin.encrypt_message = no_ciphertext
    plugin.refresh_device_lists = AsyncMock()
    a.client = _FakeClient(encrypt=plugin)

    with pytest.raises(adapter.OmemoEncryptionError):
        await a._send_encrypted_one(
            "user@example.org",
            "aesgcm://upload.example.org/f/photo.jpg#00112233",
            allow_plaintext_fallback=False,
        )
    assert a.client.plain_bodies == []

    # The opt-in still applies to ordinary text, so this is not a blanket ban.
    await a._send_encrypted_one("user@example.org", "hello")
    assert a.client.plain_bodies == ["hello"]


@pytest.mark.asyncio
async def test_edit_is_withheld_when_encryption_fails(monkeypatch):
    monkeypatch.setattr(adapter, "SLIXMPP_OMEMO_AVAILABLE", True)
    a = _omemo_adapter()
    a._registered_plugins = {"xep_0384", "xep_0308"}
    plugin = MagicMock()
    plugin.refresh_device_lists = AsyncMock()

    async def boom(stanza, recipients):
        raise RuntimeError("NoEligibleDevices")

    plugin.encrypt_message = boom
    a.client = _FakeClient(encrypt=plugin)

    result = await a.edit_message("user@example.org", "msg-1", "corrected text")

    assert result.success is False
    assert result.raw_response == {"omemo_failure": True}
    assert a.client.plain_bodies == []
    assert a.client.corrections and a.client.corrections[-1].sent is False
    assert all(s.get("mbody") != "corrected text" for s in a.client.sent_stanzas)


@pytest.mark.asyncio
async def test_edit_plaintext_fallback_is_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(adapter, "SLIXMPP_OMEMO_AVAILABLE", True)
    a = _omemo_adapter(omemo={"allow_plaintext_fallback": True})
    a._registered_plugins = {"xep_0384", "xep_0308"}
    plugin = MagicMock()
    plugin.refresh_device_lists = AsyncMock()

    async def boom(stanza, recipients):
        raise RuntimeError("NoEligibleDevices")

    plugin.encrypt_message = boom
    a.client = _FakeClient(encrypt=plugin)

    result = await a.edit_message("user@example.org", "msg-1", "corrected text")

    assert result.success is True
    assert a.client.corrections[-1].sent is True
    assert a.client.corrections[-1]["mbody"] == "corrected text"


def test_allow_plaintext_fallback_config_sources(monkeypatch):
    for name in ("XMPP_OMEMO_ALLOW_PLAINTEXT_FALLBACK",):
        monkeypatch.delenv(name, raising=False)

    assert _omemo_adapter()._omemo_plaintext_fallback is False
    assert _omemo_adapter(omemo={"allow_plaintext_fallback": True})._omemo_plaintext_fallback is True
    assert _omemo_adapter(omemo_allow_plaintext_fallback="yes")._omemo_plaintext_fallback is True

    monkeypatch.setenv("XMPP_OMEMO_ALLOW_PLAINTEXT_FALLBACK", "true")
    assert _omemo_adapter()._omemo_plaintext_fallback is True


def test_apply_yaml_config_seeds_plaintext_fallback():
    extra = adapter._apply_yaml_config(
        {},
        {
            "jid": "bot@example.org",
            "password": "secret",
            "omemo_allow_plaintext_fallback": True,
        },
    )
    assert extra["omemo"]["allow_plaintext_fallback"] is True


def test_omemo_failure_result_is_final():
    """The host must not retry it or re-send the body as plain text."""
    a = _omemo_adapter()
    result = a._omemo_failure_result(
        "user@example.org", adapter.OmemoEncryptionError("x"), action="message"
    )
    assert a._send_retry_is_final(result) is True
    assert a._send_retry_is_final(adapter.SendResult(success=False, error="other")) is False

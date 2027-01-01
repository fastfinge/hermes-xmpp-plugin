"""Inbound MUC routing with real slixmpp message XML."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from test_voice_notes import _adapter, adapter, body, msg

ROOM = "room@conference.example.org"
REPLY = "<reply xmlns='urn:xmpp:reply:0' to='%s' id='abc'/>"
REF = "<reference xmlns='urn:xmpp:reference:0' type='mention' uri='xmpp:%s'/>"


def bot(**settings):
    a = _adapter(muc_rooms=ROOM + "/Helper", muc_allowed_users=["alice@example.org"],
                 muc_require_mention=True, **settings)
    a._known_mucs = {ROOM}
    a._muc_real_jid = lambda _: "alice@example.org"
    a.handle_message = AsyncMock()
    return a


@pytest.mark.parametrize("text,xml,expected", [
    ("Привіт @helper!", "", True),
    (" Helper: привіт", "", True),
    ("HELPER, hi", "", True),
    ("@hermes", "", False),
    ("helper hi", "", False),
    ("user@helper.org", "", False),
    ("@helper-bot", "", False),
    ("@helper.dev", "", False),
    ("@helper.", "", True),
    ("> @helper\nOK", "", False),
    ("> @helper\nHelper: hi", "", True),
    ("@helper\nok", "<fallback xmlns='urn:xmpp:fallback:0' for='urn:xmpp:reply:0'>"
                     "<body start='0' end='8'/></fallback>", False),
    ("ok", REPLY % (ROOM + "/Helper"), True),
    ("ok", REPLY % (ROOM + "/bob"), False),
    ("hi", REF % (ROOM + "/Helper"), True),
    ("hi", REF % "hermes@example.org", True),
    ("hi", REF % (ROOM + "/other"), False),
    ("> Helper\nok", (REF % (ROOM + "/Helper")).replace("/>", " begin='2' end='8'/>"), False),
])
def test_routing(text, xml, expected):
    a = bot()
    asyncio.run(a._on_message(msg(body(text) + xml, frm=ROOM + "/alice", mtype="groupchat")))
    assert a.handle_message.await_count == int(expected)
    if expected:
        assert a.handle_message.await_args.args[0].text == text


def test_reply_disabled_and_dm_unaffected():
    a = bot(muc_reply_is_mention=False)
    asyncio.run(a._on_message(msg(body("ok") + REPLY % (ROOM + "/Helper"),
                                  frm=ROOM + "/alice", mtype="groupchat")))
    a.handle_message.assert_not_awaited()
    asyncio.run(a._on_message(msg(body("hello"))))
    a.handle_message.assert_awaited_once()


def test_config(monkeypatch):
    monkeypatch.setenv("XMPP_MUC_REQUIRE_MENTION", "yes")
    monkeypatch.setenv("XMPP_MUC_REPLY_IS_MENTION", "off")
    a = _adapter()
    assert a.muc_require_mention and not a.muc_reply_is_mention
    extra = adapter._apply_yaml_config({}, dict(muc_require_mention=False, muc_reply_is_mention=True))
    a = _adapter(**extra)
    assert not a.muc_require_mention and a.muc_reply_is_mention

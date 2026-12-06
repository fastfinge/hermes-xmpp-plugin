"""Outgoing wire XML for the generic attachment path (send_document/send_image_file/send_video).

The voice path has always built XEP-0066 OOB + XEP-0447 SFS; the generic path used
to send the uploaded URL as the message body only, which Conversations/Snikket,
Dino, Gajim and Monal render as a plain text link instead of a file.
"""
import base64
import hashlib
from unittest.mock import AsyncMock

import pytest
from slixmpp import ClientXMPP
from slixmpp.xmlstream import ET

from test_voice_notes import adapter

JPEG = b"\xff\xd8\xff\xe0 synthetic jpeg fixture, not a real image"
PDF = b"%PDF-1.4 synthetic pdf fixture, not a real document"
URL = "https://upload.example.org/file?download=1&token=synthetic"


def _bot(client, plugins, recipient):
    bot = object.__new__(adapter.XmppAdapter)
    bot.client = client
    bot._running = True
    bot._registered_plugins = set(plugins)
    bot._known_mucs = {"room@conference.example.org"}
    bot._known_dms = {"user@example.org"}
    return bot


def _client(monkeypatch, plugins, upload_url=URL):
    client = ClientXMPP("hermes@example.org/test", "unused")
    for plugin in plugins:
        client.register_plugin(plugin)
    upload = AsyncMock(return_value=upload_url)
    monkeypatch.setattr(client["xep_0363"], "upload_file", upload)
    sent = []
    # Capture the stream boundary; never connect, never replace Message/SFS objects.
    monkeypatch.setattr(client, "send", lambda stanza, **kwargs: sent.append(str(stanza)))
    return client, upload, sent


def _wire(sent):
    # Slixmpp omits the jabber:client namespace inherited from the open stream.
    return ET.fromstring('<stream xmlns="jabber:client">' + sent[0] + "</stream>")[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "filename,payload,recipient,mtype,media_type,disposition",
    [
        ("photo.jpg", JPEG, "user@example.org", "chat", "image/jpeg", "inline"),
        ("report.pdf", PDF, "user@example.org", "chat", "application/pdf", "attachment"),
        ("photo.jpg", JPEG, "room@conference.example.org", "groupchat", "image/jpeg", "inline"),
    ],
)
async def test_file_wire_carries_oob_and_sfs(
    tmp_path, monkeypatch, filename, payload, recipient, mtype, media_type, disposition
):
    path = tmp_path / filename
    path.write_bytes(payload)
    client, upload, sent = _client(monkeypatch, ("xep_0066", "xep_0363", "xep_0447"))
    bot = _bot(client, ("xep_0066", "xep_0363", "xep_0447"), recipient)

    result = await bot.send_document(chat_id=recipient, file_path=str(path))

    assert result.success
    upload.assert_awaited_once_with(filename=str(path), content_type=media_type)
    assert len(sent) == 1
    wire = _wire(sent)
    assert wire.get("to") == recipient and wire.get("type") == mtype
    # The regression: without OOB the file arrives as text.
    assert wire.findtext("{jabber:x:oob}x/{jabber:x:oob}url") == URL
    assert wire.findtext("{jabber:client}body") == URL

    share = wire.find("{urn:xmpp:sfs:0}file-sharing")
    assert share is not None, "SFS payload lost during stanza assignment"
    assert share.get("disposition") == disposition
    ns = "{urn:xmpp:file:metadata:0}"
    file_el = share.find(ns + "file")
    assert file_el is not None
    assert file_el.findtext(ns + "media-type") == media_type
    assert file_el.findtext(ns + "name") == path.name
    assert file_el.findtext(ns + "size") == str(len(payload))
    digest = file_el.find("{urn:xmpp:hashes:2}hash")
    assert digest is not None and digest.text
    assert base64.b64decode(digest.text) == hashlib.new(digest.get("algo"), payload).digest()
    source = share.find("{urn:xmpp:sfs:0}sources/{http://jabber.org/protocol/url-data}url-data")
    assert source is not None and source.get("target") == URL


@pytest.mark.asyncio
async def test_caption_becomes_the_body_and_oob_keeps_the_link(tmp_path, monkeypatch):
    path = tmp_path / "photo.jpg"
    path.write_bytes(JPEG)
    client, _, sent = _client(monkeypatch, ("xep_0066", "xep_0363", "xep_0447"))
    bot = _bot(client, ("xep_0066", "xep_0363", "xep_0447"), "user@example.org")

    result = await bot.send_image_file(
        chat_id="user@example.org", image_path=str(path), caption="скриншот термометра"
    )

    assert result.success
    wire = _wire(sent)
    assert wire.findtext("{jabber:client}body") == "скриншот термометра"
    assert wire.findtext("{jabber:x:oob}x/{jabber:x:oob}url") == URL
    share = wire.find("{urn:xmpp:sfs:0}file-sharing")
    assert share is not None
    assert share.get("disposition") == "inline"
    assert share.findtext(
        "{urn:xmpp:file:metadata:0}file/{urn:xmpp:file:metadata:0}desc"
    ) == "скриншот термометра"


@pytest.mark.asyncio
async def test_without_xep_0447_the_file_is_still_an_oob_attachment(tmp_path, monkeypatch):
    path = tmp_path / "report.pdf"
    path.write_bytes(PDF)
    client, _, sent = _client(monkeypatch, ("xep_0066", "xep_0363"))
    bot = _bot(client, ("xep_0066", "xep_0363"), "user@example.org")

    result = await bot.send_document(chat_id="user@example.org", file_path=str(path))

    assert result.success
    wire = _wire(sent)
    assert wire.find("{urn:xmpp:sfs:0}file-sharing") is None
    assert wire.findtext("{jabber:x:oob}x/{jabber:x:oob}url") == URL
    assert wire.findtext("{jabber:client}body") == URL

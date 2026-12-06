"""Outbound attachments to OMEMO peers: the XEP-0454 wire format.

A file for an OMEMO contact must never be uploaded in the clear and announced by
a plain https URL: the bytes are AES-256-GCM encrypted locally, the ciphertext
goes to the upload service, and only an ``aesgcm://…#iv||key`` link is sent —
inside an OMEMO-encrypted stanza.
"""
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from test_voice_notes import adapter

URL = "https://upload.example.org/u/photo.jpg"
JPEG = b"\xff\xd8\xff\xe0" + b"synthetic jpeg fixture, not a real image" * 10


class _Upload:
    def __init__(self, url: str = URL) -> None:
        self.url = url
        self.kw = None
        self.payload = None

    async def __call__(self, **kwargs):
        self.kw = kwargs
        stream = kwargs.get("input_file")
        self.payload = stream.getvalue() if hasattr(stream, "getvalue") else b""
        return self.url


class _UploadPlugin:
    def __init__(self, upload: _Upload) -> None:
        self.upload_file = upload


def _bot():
    """Adapter with a stub upload service and a recorder for encrypted sends."""
    upload = _Upload()
    bot = object.__new__(adapter.XmppAdapter)
    bot.client = {"xep_0363": _UploadPlugin(upload)}
    bot._running = True
    bot._registered_plugins = {"xep_0363", "xep_0384"}
    bot._plaintext_peers = frozenset()
    sent = []

    async def _send_encrypted_one(chat_id, content):
        sent.append((chat_id, content))
        return adapter.SendResult(success=True, message_id=f"id{len(sent)}", raw_response=None)

    bot._send_encrypted_one = _send_encrypted_one
    return bot, upload, sent


@pytest.mark.asyncio
async def test_file_goes_out_as_an_aesgcm_link_and_only_the_ciphertext_is_uploaded(tmp_path):
    path = tmp_path / "photo.jpg"
    path.write_bytes(JPEG)
    bot, upload, sent = _bot()

    result = await bot._upload_and_send_encrypted("user@example.org", str(path), None)

    assert result.success
    assert len(sent) == 1
    chat_id, link = sent[0]
    assert chat_id == "user@example.org"
    assert link.startswith("aesgcm://upload.example.org/u/photo.jpg#")
    fragment = link.split("#", 1)[1]
    # XEP-0454 §"The AESGCM URI scheme": 12-byte IV + 32-byte key as hex.
    assert len(fragment) == 88, "24 hex IV + 64 hex key, not a 16-byte IV (96)"
    fetch_url, iv, key = adapter._parse_aesgcm_url(link)
    assert fetch_url == URL
    assert len(iv) == 12
    assert len(key) == 32
    # The upload service received ciphertext, and it decrypts back with the
    # key that travelled inside the (OMEMO-encrypted) message body.
    assert upload.payload != JPEG
    assert AESGCM(key).decrypt(iv, upload.payload, None) == JPEG
    # Original name and type: clients classify the link by its extension, and a
    # ".enc" name makes them show an opaque document instead of the picture.
    assert upload.kw["filename"] == "photo.jpg"
    assert upload.kw["content_type"] == "image/jpeg"


@pytest.mark.asyncio
async def test_caption_is_sent_as_its_own_encrypted_message(tmp_path):
    path = tmp_path / "photo.jpg"
    path.write_bytes(JPEG)
    bot, _, sent = _bot()

    result = await bot._upload_and_send_encrypted(
        "user@example.org", str(path), "смотри фото"
    )

    assert result.success
    assert [content for _, content in sent][0] == "смотри фото"
    link = sent[1][1]
    # The link must be the whole body: clients only auto-detect it alone.
    assert link.startswith("aesgcm://")
    assert len(link.split("#", 1)[1]) == 88


@pytest.mark.asyncio
async def test_upload_failure_is_reported_not_sent(tmp_path):
    path = tmp_path / "photo.jpg"
    path.write_bytes(JPEG)
    bot, _, sent = _bot()

    async def boom(**kwargs):
        raise RuntimeError("slot request failed")

    bot.client["xep_0363"].upload_file = boom

    result = await bot._upload_and_send_encrypted("user@example.org", str(path), None)

    assert result.success is False
    assert "slot request failed" in (result.error or "")
    assert sent == []


@pytest.mark.asyncio
async def test_encryption_failure_fails_closed_and_is_final(tmp_path):
    """A file that cannot be encrypted is withheld — never retried or re-sent as a link.

    Same contract as a text message: raising out of the send would leave the host
    free to retry, and a retry that falls back to the plain https upload is the
    exact leak this path exists to prevent.
    """
    path = tmp_path / "photo.jpg"
    path.write_bytes(JPEG)
    bot, _, sent = _bot()
    warned = []

    async def boom(chat_id, content):
        raise adapter.OmemoEncryptionError("no eligible devices")

    async def warn(chat_id):
        warned.append(chat_id)

    bot._send_encrypted_one = boom
    bot._warn_omemo_failure = warn

    result = await bot._upload_and_send_encrypted("user@example.org", str(path), None)

    assert result.success is False
    assert result.retryable is False
    assert bot._send_retry_is_final(result), "host would retry and re-send plaintext"
    assert warned == ["user@example.org"]
    assert sent == []

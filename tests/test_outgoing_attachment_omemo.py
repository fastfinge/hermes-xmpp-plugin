"""Outbound attachments to OMEMO peers: the XEP-0454 wire format.

A file for an OMEMO contact must never be uploaded in the clear and announced by
a plain https URL: the bytes are AES-256-GCM encrypted locally, the ciphertext
goes to the upload service, and only an ``aesgcm://…#iv||key`` link is sent —
inside an OMEMO-encrypted stanza.
"""
import glob
import os
import tempfile

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from test_voice_notes import adapter

URL = "https://upload.example.org/u/photo.jpg"
JPEG = b"\xff\xd8\xff\xe0" + b"synthetic jpeg fixture, not a real image" * 10


def _leftover_ciphertexts():
    """Temp ciphertexts the send left behind (it must leave none)."""
    pattern = os.path.join(
        tempfile.gettempdir(), adapter._ENCRYPT_TMP_PREFIX + "*"
    )
    return glob.glob(pattern)


class _Upload:
    def __init__(self, url: str = URL) -> None:
        self.url = url
        self.kw = None
        self.payload = None

    async def __call__(self, **kwargs):
        self.kw = kwargs
        # The real slixmpp plugin seeks to the end to size the slot, so read the
        # whole stream and put it back rather than assuming position 0.
        stream = kwargs.get("input_file")
        if stream is None:
            self.payload = b""
        else:
            pos = stream.tell()
            stream.seek(0)
            self.payload = stream.read()
            stream.seek(pos)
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

    async def _send_encrypted_one(chat_id, content, **kwargs):
        sent.append((chat_id, content, kwargs))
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
    chat_id, link, kwargs = sent[0]
    assert chat_id == "user@example.org"
    assert kwargs.get("allow_plaintext_fallback") is False, (
        "the link must never fall back to a plaintext send — it carries the key"
    )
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
    assert [content for _, content, _ in sent][0] == "смотри фото"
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

    async def boom(chat_id, content, **kwargs):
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


@pytest.mark.asyncio
async def test_large_file_is_streamed_and_still_one_valid_aesgcm_blob(tmp_path, monkeypatch):
    """A multi-chunk file is encrypted through disk, not RAM, and stays wire-compatible.

    ``send_video`` can hand over a file far bigger than the gateway's RAM budget,
    so the plaintext is read and the ciphertext written a chunk at a time. The
    bytes on the wire must still be exactly ``AESGCM.encrypt()``'s output —
    ciphertext followed by the 16-byte tag — or every receiver fails to decrypt.
    """
    size = 2 * adapter._ENCRYPT_CHUNK + 4096  # several chunks, ragged tail
    data = bytes(range(256)) * (size // 256) + b"tail"
    path = tmp_path / "clip.mp4"
    path.write_bytes(data)
    bot, upload, sent = _bot()

    # Prove nothing reads the whole file: the old implementation did exactly this.
    def _no_full_read(self):
        raise AssertionError(f"read_bytes() on {self} — file was not streamed")

    monkeypatch.setattr(type(path), "read_bytes", _no_full_read)

    result = await bot._upload_and_send_encrypted("user@example.org", str(path), None)

    assert result.success
    assert upload.payload is not None and upload.kw is not None
    fetch_url, iv, key = adapter._parse_aesgcm_url(sent[0][1])
    assert upload.payload == AESGCM(key).encrypt(iv, data, None)
    assert AESGCM(key).decrypt(iv, upload.payload, None) == data
    assert upload.kw["content_type"] == "video/mp4"
    assert fetch_url == URL
    assert _leftover_ciphertexts() == [], "temp ciphertext left on disk"


@pytest.mark.asyncio
async def test_temp_ciphertext_is_removed_when_the_upload_fails(tmp_path):
    path = tmp_path / "photo.jpg"
    path.write_bytes(JPEG)
    bot, _, _ = _bot()

    async def boom(**kwargs):
        raise RuntimeError("slot request failed")

    bot.client["xep_0363"].upload_file = boom

    result = await bot._upload_and_send_encrypted("user@example.org", str(path), None)

    assert result.success is False
    assert _leftover_ciphertexts() == [], "failed upload left the ciphertext behind"

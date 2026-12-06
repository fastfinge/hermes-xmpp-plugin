"""Inbound attachments: detection and classification.

An authorized contact can send a picture, a video or a document as XEP-0066
OOB, as XEP-0447 SFS, or — when the chat is OMEMO-encrypted — as a bare
``aesgcm://`` link inside the decrypted body (XEP-0454). All three arrive
identically shaped to the adapter: one attachment and no text. The voice path
owns audio; everything else must reach the agent as a real attachment instead of
being dropped.
"""
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from slixmpp.xmlstream import ET

from test_voice_notes import adapter


class _Stanza:
    """Minimal stanza stand-in: the extractor reads ``.xml`` only."""

    def __init__(self, xml):
        self.xml = xml


def _oob(url: str) -> _Stanza:
    xml = ET.Element("message")
    x = ET.SubElement(xml, "{jabber:x:oob}x")
    ET.SubElement(x, "{jabber:x:oob}url").text = url
    return _Stanza(xml)


def _sfs(url: str, media_type: str) -> _Stanza:
    xml = ET.Element("message")
    fs = ET.SubElement(xml, "{urn:xmpp:sfs:0}file-sharing")
    sources = ET.SubElement(fs, "{urn:xmpp:sfs:0}sources")
    ET.SubElement(
        sources, "{http://jabber.org/protocol/url-data}url-data", {"target": url}
    )
    f = ET.SubElement(fs, "{urn:xmpp:file:metadata:0}file")
    ET.SubElement(f, "{urn:xmpp:file:metadata:0}media-type").text = media_type
    return _Stanza(xml)


def _aesgcm_link(path_name: str = "photo.jpg.enc", key=None, iv=None) -> str:
    key = key or os.urandom(32)
    iv = iv or os.urandom(12)
    return (
        f"aesgcm://upload.example.org/u/{path_name}#" + (iv + key).hex()
    )


def test_oob_image_is_detected_as_an_image():
    att = adapter._extract_media_attachment(
        _oob("https://upload.example.org/u/photo.png"), ""
    )
    assert att is not None
    assert (att.mime, att.ext, att.encrypted) == ("image/png", ".png", False)


def test_sfs_document_uses_the_declared_media_type():
    att = adapter._extract_media_attachment(
        _sfs("https://upload.example.org/u/report.pdf", "application/pdf"), ""
    )
    assert att is not None
    assert att.mime == "application/pdf"


def test_omemo_attachment_keeps_the_original_extension_from_the_ciphertext_name():
    att = adapter._extract_media_attachment(_Stanza(ET.Element("message")), _aesgcm_link())
    assert att is not None
    assert att.encrypted is True
    # "photo.jpg.enc" → the .enc wrapper is stripped, so clients (and the cache)
    # still see a picture rather than an opaque blob.
    assert (att.mime, att.ext) == ("image/jpeg", ".jpg")


def test_audio_stays_with_the_voice_path():
    stanza = _oob("https://upload.example.org/u/note.ogg")
    assert adapter._extract_media_attachment(stanza, "") is None
    assert adapter._extract_voice_attachment(stanza, "") is not None


def test_a_captioned_message_is_not_treated_as_a_bare_attachment():
    stanza = _oob("https://upload.example.org/u/photo.png")
    assert adapter._extract_media_attachment(stanza, "смотри что нашёл") is None


def test_an_untyped_plain_link_stays_text():
    stanza = _oob("https://example.org/some/page")
    assert adapter._extract_media_attachment(stanza, "") is None


def test_encrypted_body_decrypts_with_the_fragment_key():
    key, iv = os.urandom(32), os.urandom(12)
    plaintext = b"\x89PNG\r\n\x1a\n" + b"synthetic image bytes"
    blob = AESGCM(key).encrypt(iv, plaintext, None)
    link = _aesgcm_link(key=key, iv=iv)

    fetch_url, iv2, key2 = adapter._parse_aesgcm_url(link)
    assert fetch_url.startswith("https://upload.example.org/u/photo.jpg.enc")
    assert (len(iv2), len(key2)) == (12, 32)
    assert AESGCM(key2).decrypt(iv2, blob, None) == plaintext

"""Ziyaretçi şifrelemesini çevrimdışı sınar."""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from hashlib import sha256

import pytest

from dokuders.crypto import DecryptError, LearnerCipher, derive_keys, is_sealed, new_session_token


_LOCATION = "lessons.content"


def test_derive_keys():
    """Oturum özetiyle şifreleme anahtarının ayrı ve belirlenebilir olduğunu doğrular."""
    token = new_session_token()
    session_hash, key = derive_keys(token)
    assert len(token) == 43 and new_session_token() != token
    assert session_hash == sha256(token.encode()).hexdigest()
    assert len(key) == 32 and key.hex() != session_hash
    assert derive_keys(token) == (session_hash, key)


@pytest.mark.parametrize("token", ["a" * 32, "a" * 44, "a" * 42 + "!", "a" * 43 + "\n"])
def test_derive_keys_rejects_invalid_token(token):
    """Sunucunun ürettiği biçime uymayan oturum anahtarlarını reddeder."""
    with pytest.raises(ValueError):
        derive_keys(token)


def test_sealed_text_uses_v2_and_hides_short_lengths():
    """Kısa metinleri aynı uzunluk kovasında ve v2 önekiyle saklar."""
    cipher = LearnerCipher(bytes(32), 1)
    short, long = (cipher.seal_text(value, "courses.level") for value in ("a" * 3, "b" * 40))
    assert short.startswith("enc:v2:") and long.startswith("enc:v2:")
    assert len(short) == len(long)
    assert len(urlsafe_b64decode(short.removeprefix("enc:v2:"))) == 12 + 64 + 16


def test_seal_text_hides_encoding_error_input():
    """UTF-8 olarak kodlanamayan öğrenci metnini hata mesajına eklemez."""
    cipher = LearnerCipher(bytes(32), 1)
    marker = "GIZLI_ISARET_42"
    with pytest.raises(ValueError) as error:
        cipher.seal_text(marker + "\ud800", "courses.goal")
    assert type(error.value) is ValueError
    assert marker not in str(error.value)
    assert error.value.__suppress_context__


def test_sealed_text_and_json():
    """Türkçe metnin ve iç içe JSON'un rastgele nonce ile gidip döndüğünü doğrular."""
    cipher = LearnerCipher(bytes(32), 1)
    value = "Gizli öğrenci verisi"
    sealed = cipher.seal_text(value, _LOCATION)
    assert is_sealed(sealed) and not is_sealed(value)
    assert cipher.seal_text(value, _LOCATION) != sealed
    assert cipher.open_text(sealed, _LOCATION) == value
    obj = {"alan": [value, False, None]}
    envelope = cipher.seal_json(obj, _LOCATION)
    assert is_sealed(envelope) and not is_sealed(obj)
    assert cipher.open_json(envelope, _LOCATION) == obj


def test_invalid_ciphertext():
    """Yanlış anahtarın, farklı öğrencinin ve değiştirilmiş metnin reddedildiğini doğrular."""
    cipher = LearnerCipher(bytes(32), 1)
    sealed = cipher.seal_text("gizli", _LOCATION)
    raw = bytearray(urlsafe_b64decode(sealed.removeprefix("enc:v2:")))
    raw[-1] ^= 1
    # İçerik ve biçim hatalarının tümü aynı güvenli hatayı vermeli.
    for reader, candidate in (
        (LearnerCipher(b"x" * 32, 1), sealed),
        (LearnerCipher(bytes(32), 2), sealed),
        (cipher, "enc:v2:" + urlsafe_b64encode(raw).decode()),
        (cipher, sealed.replace("enc:v2:", "enc:v1:", 1)),
        (cipher, "eski düz metin"),
        (cipher, "enc:v2:!!!!"),
    ):
        with pytest.raises(DecryptError):
            reader.open_text(candidate, _LOCATION)
    with pytest.raises(DecryptError):
        cipher.open_json(cipher.seal_json({"blocks": []}, _LOCATION), "courses.scope_report")
    with pytest.raises(DecryptError):
        cipher.open_json({"sealed": sealed}, _LOCATION)

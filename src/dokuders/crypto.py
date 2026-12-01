"""Ziyaretçi içeriğini öğrenciye ve konuma bağlı AES-GCM ile şifreler.

v2 zarfında UTF-8 verisinin önüne dört baytlık uzunluk eklenir ve toplam
boyut sıfırlarla 64 baytın katına tamamlanır. Böylece yalnız boyut kovası
görünür.
"""

import base64
import json
import re
import secrets
from hashlib import sha256
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


_PREFIX = "enc:v2:"
_NONCE_SIZE = 12
_LENGTH_SIZE = 4
_BUCKET_SIZE = 64
_SESSION_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


class DecryptError(ValueError):
    """Şifreli veri açılamadığında içerik taşımayan hata."""


def new_session_token() -> str:
    """F14'ün çereze koyacağı 256 bitlik rastgele oturum anahtarını üretir."""
    return secrets.token_urlsafe(32)


def derive_keys(session_token: str) -> tuple[str, bytes]:
    """Tarayıcı anahtarından oturum özeti ve şifreleme anahtarı türetir.

    F14, sunucunun secrets ile ürettiği 256 bitlik anahtarı çereze koyar.
    Anahtarı her zaman sunucu seçer. Biçim denetimi yanlışlıkla kısa veya
    hatalı anahtar kullanımını önler, rastgeleliği secrets sağlar.
    Oturum özeti öğrenci satırını bulmak için saklanır. Şifreleme anahtarı
    yalnız istek boyunca bellekte kullanılır.

    Args:
        session_token: Tarayıcının rastgele oturum anahtarı.

    Returns:
        SHA-256 hex özeti ve 32 baytlık AES anahtarı.

    Raises:
        ValueError: Oturum anahtarının biçimi geçersizse.
    """
    if not isinstance(session_token, str) or _SESSION_TOKEN.fullmatch(session_token) is None:
        raise ValueError("Oturum anahtarı 43 Base64url karakterinden oluşmalı.")
    token = session_token.encode("ascii")
    # HKDF doğrudan oturum anahtarını kullanır, saklanan özet şifreleme anahtarını açığa çıkarmaz.
    key = HKDF(
        algorithm=hashes.SHA256(), length=32,
        salt=b"dokuders", info=b"dokuders-visitor-enc-v1",
    ).derive(token)
    return sha256(token).hexdigest(), key


def is_sealed(value: object) -> bool:
    """Metnin veya tek alanlı JSON zarfının şifreli biçim işaretini tanır."""
    if isinstance(value, dict) and value.keys() == {"sealed"}:
        value = value["sealed"]
    return isinstance(value, str) and value.startswith(_PREFIX)


class LearnerCipher:
    """AES-GCM ile metin ve JSON verisini korur."""

    def __init__(self, enc_key: bytes, learner_id: int):
        """Şifreleyiciyi bir öğrenciye bağlar.

        AAD, şifreli veriyi tablo ve sütun konumuna bağlar. Öğrenci
        kimliğini de bağlamak, oturum anahtarına ek bir koruma katmanı sağlar.

        Args:
            enc_key: Oturumdan türetilen 32 baytlık AES anahtarı.
            learner_id: Korunan içeriğin ait olduğu öğrenci.

        Raises:
            ValueError: Anahtar 32 bayt değilse.
        """
        if len(enc_key) != 32:
            raise ValueError("Şifreleme anahtarı 32 bayt olmalı.")
        self._learner_id = learner_id
        self._aes = AESGCM(enc_key)

    @property
    def learner_id(self) -> int:
        """Şifreleyiciye bağlı öğrenci kimliğini döndürür."""
        return self._learner_id

    def _aad(self, location: str) -> bytes:
        """Öğrenci kimliğini ve tablo ile sütun konumunu AAD olarak kodlar."""
        # shortcut: Aynı sütundaki iki satırın takası saptanmaz. Satır kimliği INSERT öncesinde yoktur.
        # Amaç işletmeciye karşı bütünlük değil gizliliktir. Bütünlük gerekirse satır kimliğini önceden ayır.
        return f"dokuders:v1:{self.learner_id}:{location}".encode()

    def seal_text(self, value: str, location: str) -> str:
        """Metni doldurur ve konuma bağlı, sürüm önekli Base64url zarfına şifreler."""
        try:
            data = value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Öğrenci metni UTF-8 olarak kodlanamadı.") from None
        plaintext = len(data).to_bytes(_LENGTH_SIZE, "big") + data
        plaintext += bytes(-len(plaintext) % _BUCKET_SIZE)
        nonce = secrets.token_bytes(_NONCE_SIZE)
        sealed = nonce + self._aes.encrypt(nonce, plaintext, self._aad(location))
        return _PREFIX + base64.urlsafe_b64encode(sealed).decode("ascii")

    def open_text(self, value: str, location: str) -> str:
        """Şifreli metni doğrular ve UTF-8 olarak açar.

        Kanonik zarfı denetlemek, kodlama değişikliklerinin de şifre
        doğrulamasıyla aynı hatayı vermesini sağlar.

        Args:
            value: Sürüm önekli Base64url zarfı.
            location: Verinin tablo.sütun biçimindeki konumu.

        Returns:
            Doğrulanmış açık metin.

        Raises:
            DecryptError: Zarf, şifre veya UTF-8 geçersizse.
        """
        # Eksik önek ve kanonik olmayan kodlamayı açık metin sayma.
        try:
            if not isinstance(value, str) or not value.startswith(_PREFIX):
                raise ValueError
            encoded = value[len(_PREFIX):]
            raw = base64.urlsafe_b64decode(encoded)
            if base64.urlsafe_b64encode(raw).decode("ascii") != encoded:
                raise ValueError
            plaintext = self._aes.decrypt(raw[:_NONCE_SIZE], raw[_NONCE_SIZE:], self._aad(location))
            end = _LENGTH_SIZE + int.from_bytes(plaintext[:_LENGTH_SIZE], "big")
            if end + (-end % _BUCKET_SIZE) != len(plaintext):
                raise ValueError
            return plaintext[_LENGTH_SIZE:end].decode("utf-8")
        except (InvalidTag, ValueError, TypeError):
            raise DecryptError("Şifreli öğrenci verisi açılamadı.") from None

    def seal_json(self, obj: Any, location: str) -> dict[str, str]:
        """JSON değerini konuma bağlı tek alanlı bir şifreli zarfa koyar."""
        return {"sealed": self.seal_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), location)}

    def open_json(self, value: dict, location: str) -> Any:
        """JSON zarfını açar ve doğrulanmış JSON değerini döndürür.

        Zarf denetimi, düz JSON ile bozuk veya değiştirilmiş veriyi
        sessizce kabul etmeyi önler.

        Args:
            value: Şifreli JSON zarfı.
            location: Verinin tablo.sütun biçimindeki konumu.

        Returns:
            Açılmış JSON değeri.

        Raises:
            DecryptError: Zarf, şifre veya JSON geçersizse.
        """
        # Zarf şekli geçerliyse içeriği aç ve JSON olarak çöz.
        if not isinstance(value, dict) or not is_sealed(value):
            raise DecryptError("Şifreli öğrenci verisi açılamadı.")
        try:
            return json.loads(self.open_text(value["sealed"], location))
        except json.JSONDecodeError:
            raise DecryptError("Şifreli öğrenci verisi açılamadı.") from None


def require_cipher(kind: str, learner_id: int, cipher: LearnerCipher | None, *, writing: bool) -> None:
    """Öğrenci türüne ve kimliğine göre şifreleyici kullanımını zorunlu kılar.

    Tür, repository'nin veritabanından okuduğu öğrenci kaydından gelir.
    Varsayılan bir tür kullanmak yanlışlıkla
    ziyaretçi içeriğinin açık kaydedilmesine yol açabilir.

    Args:
        kind: Doğrulanmış öğrenci türü.
        learner_id: Verinin sahibi.
        cipher: İstek için türetilmiş şifreleyici.
        writing: İşlem veri yazıyorsa doğru.

    Raises:
        ValueError: Tür, şifreleyici varlığı veya bağlı kimlik uygun değilse.
    """
    # Bilinmeyen türü ve yanlış öğrenciye bağlı anahtarı işlemeden reddet.
    if kind not in ("owner", "visitor"):
        raise ValueError("Öğrenci türü geçersiz.")
    if cipher is not None and cipher.learner_id != learner_id:
        raise ValueError("Şifreleyici başka bir öğrenciye bağlı.")
    if kind == "owner" and cipher is not None:
        raise ValueError("Sahip verisi için şifreleyici kullanılamaz.")
    if kind == "visitor" and cipher is None:
        raise ValueError("Ziyaretçi verisi şifresiz yazılamaz." if writing else "Ziyaretçi verisi şifresiz okunamaz.")

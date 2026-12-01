"""API başlangıcında PostgreSQL şemasını hazırlayan işlevi sunar."""

from importlib.resources import files

import psycopg


_SCHEMA_LOCK = 0x444F4B03


def apply_schema(dsn: str) -> None:
    """Paketle dağıtılan SQL şemasını verilen PostgreSQL bağlantısında uygular.

    F02'de kaynak kataloğu API açılışında kurulur. Tekrar çalıştırılabilen SQL,
    F04'te var olan veritabanlarına Sphinx desteğini de getirir.

    Args:
        dsn: Şemanın uygulanacağı PostgreSQL bağlantı adresi.

    Raises:
        OSError: Paket içindeki şema dosyası okunamazsa.
        psycopg.Error: Bağlantı veya şema transaction'ı başarısızsa.
    """
    # Paket kaynağını kullanarak çalışma dizininden bağımsız biçimde SQL'i bul.
    schema = files(__package__).joinpath("schema.sql").read_text(encoding="utf-8")
    # Bağlantı bağlamı başarılı değişiklikleri commit eder, hata varsa rollback yapar.
    with psycopg.connect(dsn, connect_timeout=2) as connection:
        # Eşzamanlı API başlangıçları şema geçişlerini aynı transaction kilidiyle sıraya alır.
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK,))
        connection.execute(schema)

"""Ortak test kimliğini ve geliştirme verisinden ayrı PostgreSQL bağlantısını sağlar."""

import os

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.errors import DuplicateDatabase

from dokuders import db


def require_test_dsn(dsn: str) -> None:
    """Şema veya veri yazmadan önce DSN'nin açıkça bir test veritabanı seçtiğini doğrular.

    URI ve anahtar-değer biçimlerini libpq ile ayrıştırır. Adı eksik olan bir
    adresi de reddeder, çünkü libpq böyle bir adreste ortamın varsayılanına dönebilir.
    """
    if not conninfo_to_dict(dsn).get("dbname", "").endswith("_test"):
        pytest.fail("Test bağlantısının veritabanı adı _test ile bitmeli.")


@pytest.fixture(scope="session")
def test_database():
    """SQL testleri için aynı sunucuda ayrı veritabanı hazırlar.

    TEST_PG_DSN bir geliştirme adı verirse türetilen `_test` veritabanını
    `postgres` bakım bağlantısından oluşturur. Şema ve vector eklentisi
    yalnız doğrulanmış test adresine uygulanır. Test başına şema ve veri
    temizliğini bu adresi kullanan `test_schema` fixture'ı yapar.
    """
    dsn = os.getenv("TEST_PG_DSN")
    if not dsn:
        pytest.skip("TEST_PG_DSN tanımlı değil")
    database = conninfo_to_dict(dsn).get("dbname", "")
    test_dsn = make_conninfo(dsn, options="-c search_path=public")
    if database and not database.endswith("_test"):
        test_dsn = make_conninfo(test_dsn, dbname=f"{database}_test")
        require_test_dsn(test_dsn)
        maintenance = make_conninfo(dsn, dbname="postgres")
        with psycopg.connect(maintenance, autocommit=True, connect_timeout=2) as admin:
            try:
                admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(
                    sql.Identifier(conninfo_to_dict(test_dsn)["dbname"]),
                ))
            except DuplicateDatabase:
                pass
    require_test_dsn(test_dsn)
    db.apply_schema(test_dsn)
    return test_dsn


@pytest.fixture(autouse=True)
def clear_development_dsn(monkeypatch):
    """Birim testlerinin kabuktan gelen geliştirme bağlantısını kullanmasını önler.

    SQL testleri kendi şema adresini `test_schema` ile alır. Bağlantı
    davranışını taklit eden birim testleri kendi PG_DSN değerini kurar.
    """
    monkeypatch.delenv("PG_DSN", raising=False)


@pytest.fixture
def owner_key(monkeypatch):
    """API başlangıcı ve sahip girişi için yeterli uzunlukta test parolası verir."""
    key = "test-kurulumu-icin-sahip-anahtari"
    monkeypatch.setenv("OWNER_KEY", key)
    return key

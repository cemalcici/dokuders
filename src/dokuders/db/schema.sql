-- Embedding araması için gereken pgvector uzantısını tekrar başlatmalarda da güvenle hazırla.
CREATE EXTENSION IF NOT EXISTS vector;

-- Dokümantasyon kaynaklarının kök URL'sini ve içindekiler biçimini saklar.
CREATE TABLE IF NOT EXISTS sources (
    id serial PRIMARY KEY,
    slug text UNIQUE NOT NULL,
    name text NOT NULL,
    docs_url text NOT NULL,
    toc_format text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- F02'de kurulan veritabanlarında da Sphinx biçimine izin ver.
ALTER TABLE sources DROP CONSTRAINT IF EXISTS sources_toc_format_check;
ALTER TABLE sources ADD CONSTRAINT sources_toc_format_check CHECK (toc_format IN ('llms_txt', 'sphinx', 'html'));

-- PySpark ayrı bir Sphinx sitesidir. "PySpark ile unit test" demo akışının belgeleri oradadır.
INSERT INTO sources (slug, name, docs_url, toc_format)
VALUES
    ('dbt', 'dbt', 'https://docs.getdbt.com', 'llms_txt'),
    ('spark', 'Apache Spark', 'https://spark.apache.org/docs/latest/', 'html'),
    ('pyspark', 'PySpark', 'https://spark.apache.org/docs/latest/api/python/', 'sphinx'),
    ('airflow', 'Apache Airflow', 'https://airflow.apache.org/docs/apache-airflow/stable/', 'sphinx')
-- F04 adres ve adapter düzeltmelerini mevcut kaynak kimliklerini koruyarak uygula.
ON CONFLICT (slug) DO UPDATE SET
    name = EXCLUDED.name,
    docs_url = EXCLUDED.docs_url,
    toc_format = EXCLUDED.toc_format;

CREATE EXTENSION IF NOT EXISTS vector;

-- Dokümantasyon kaynaklarının kök URL'sini ve içindekiler biçimini saklar.
CREATE TABLE IF NOT EXISTS sources (
    id serial PRIMARY KEY,
    slug text UNIQUE NOT NULL,
    name text NOT NULL,
    docs_url text NOT NULL,
    toc_format text NOT NULL CHECK (toc_format IN ('llms_txt', 'html')),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Başlangıç kaynakları dbt için llms.txt, Apache Spark ve Apache Airflow için HTML kullanır.
INSERT INTO sources (slug, name, docs_url, toc_format)
VALUES
    ('dbt', 'dbt', 'https://docs.getdbt.com', 'llms_txt'),
    ('spark', 'Apache Spark', 'https://spark.apache.org/docs/latest/', 'html'),
    ('airflow', 'Apache Airflow', 'https://airflow.apache.org/docs/', 'html')
ON CONFLICT (slug) DO NOTHING;

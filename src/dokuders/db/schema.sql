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

-- Öğrencinin hedefini ve kursun yaşam döngüsünü saklar. Thread ve embedding
-- modeli kursa bağlanır ki görüşme sürdürülebilsin ve doğru koleksiyon aransın.
CREATE TABLE IF NOT EXISTS courses (
    id serial PRIMARY KEY,
    title text NOT NULL,
    goal text NOT NULL,
    level text,
    source_id int NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    status text NOT NULL DEFAULT 'grilling'
        CHECK (status IN ('grilling', 'awaiting_approval', 'active', 'completed')),
    thread_id text UNIQUE NOT NULL,
    embedding_model text NOT NULL,
    scope_report jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Müfredatın modül sırasını ve sayfalarını saklar. Sayfalar ancak onaydan
-- sonra çekildiği için URL listesi ve yükleme zamanı ayrı tutulur.
CREATE TABLE IF NOT EXISTS modules (
    id serial PRIMARY KEY,
    course_id int NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    position int NOT NULL,
    title text NOT NULL,
    summary text NOT NULL DEFAULT '',
    page_urls text[] NOT NULL DEFAULT '{}',
    ingested_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (course_id, position)
);

-- Ders planını, doğrulanmış içeriği ve üretim durumunu saklar. Uyarlama
-- notu, önceki sonuçların üretilen dersi nasıl etkilediğini gösterir.
CREATE TABLE IF NOT EXISTS lessons (
    id serial PRIMARY KEY,
    module_id int NOT NULL REFERENCES modules(id) ON DELETE CASCADE,
    position int NOT NULL,
    title text NOT NULL,
    objective text NOT NULL DEFAULT '',
    status text NOT NULL DEFAULT 'planned' CHECK (status IN ('planned', 'generating', 'ready', 'failed')),
    content jsonb,
    adaptation_note text,
    generated_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (module_id, position)
);

-- İngilizce terimleri ve Türkçe açıklamalarını saklar. Derslerin aynı
-- terimleri tutarlı kullanabilmesi için her terim kurs başına bir kez yer alır.
CREATE TABLE IF NOT EXISTS glossary (
    id serial PRIMARY KEY,
    course_id int NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    term text NOT NULL,
    explanation text NOT NULL,
    source_url text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS glossary_course_term_idx ON glossary (course_id, lower(term));

-- Öğrencinin ders durumunu ve zamanlarını saklar. Öğrenme süreci içerik
-- üretiminden bağımsız ilerlediği için dersin üretim durumu ayrı kalır.
CREATE TABLE IF NOT EXISTS progress (
    lesson_id int PRIMARY KEY REFERENCES lessons(id) ON DELETE CASCADE,
    status text NOT NULL CHECK (status IN ('not_started', 'in_progress', 'completed')),
    started_at timestamptz,
    completed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Her quiz denemesini saklar. Deneme sayısı ve seçimler sonraki dersin
-- öğrencinin zorlandığı konulara uyarlanmasını sağlar.
CREATE TABLE IF NOT EXISTS quiz_attempts (
    id serial PRIMARY KEY,
    lesson_id int NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
    block_index int NOT NULL,
    chosen_option int NOT NULL,
    is_correct boolean NOT NULL,
    attempt_no int NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (lesson_id, block_index, attempt_no)
);

-- Açık uçlu cevapları saklar. Sonuç ve geri bildirim sonradan doldurulur,
-- böylece cevap kaydı değerlendirme tamamlanmadan yapılabilir.
CREATE TABLE IF NOT EXISTS exercise_submissions (
    id serial PRIMARY KEY,
    lesson_id int NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
    block_index int NOT NULL,
    answer text NOT NULL,
    verdict text CHECK (verdict IN ('correct', 'partial', 'incorrect')),
    feedback text,
    evaluated_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS exercise_submissions_lesson_block_idx ON exercise_submissions (lesson_id, block_index);

-- Öğrenme günlüğü yalnız eklenir. Repository'de bu tablo için UPDATE veya DELETE işlevi yoktur.
-- Kurs veya ders silinse de olayın içeriği ve öğrenciye ait kanıt korunur.
CREATE TABLE IF NOT EXISTS learning_events (
    id bigserial PRIMARY KEY,
    course_id int NULL REFERENCES courses(id) ON DELETE SET NULL,
    lesson_id int NULL REFERENCES lessons(id) ON DELETE SET NULL,
    kind text NOT NULL CHECK (kind IN (
        'course_requested', 'grilling_answer', 'quiz_attempt', 'exercise_feedback',
        'chat_question', 'lesson_completed', 'learner_correction'
    )),
    payload jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS learning_events_course_idx ON learning_events (course_id);
-- Kurs silinince aynı statement hem course_id hem lesson_id için SET NULL çalıştırır;
-- lesson_id kontrolü anında yapılırsa silinmekte olan derse takılır. Kontrol commit'e ertelenir.
ALTER TABLE learning_events ALTER CONSTRAINT learning_events_lesson_id_fkey DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE learning_events ALTER CONSTRAINT learning_events_course_id_fkey DEFERRABLE INITIALLY DEFERRED;

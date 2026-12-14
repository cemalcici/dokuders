-- Embedding araması için gereken pgvector uzantısını tekrar başlatmalarda da güvenle hazırla.
CREATE EXTENSION IF NOT EXISTS vector;

-- PGVector ile aynı şemayı sağlayıcı anahtarı olmadan hazırla.
CREATE TABLE IF NOT EXISTS langchain_pg_collection (
    uuid uuid PRIMARY KEY,
    name varchar UNIQUE NOT NULL,
    cmetadata json
);
CREATE TABLE IF NOT EXISTS langchain_pg_embedding (
    id varchar PRIMARY KEY,
    collection_id uuid REFERENCES langchain_pg_collection(uuid) ON DELETE CASCADE,
    embedding vector,
    document varchar,
    cmetadata jsonb
);
CREATE INDEX IF NOT EXISTS ix_cmetadata_gin ON langchain_pg_embedding USING gin (cmetadata jsonb_path_ops);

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
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'sources'::regclass AND conname = 'sources_toc_format_check'
          AND convalidated
          AND pg_get_constraintdef(oid) =
              $check$CHECK ((toc_format = ANY (ARRAY['llms_txt'::text, 'sphinx'::text, 'html'::text])))$check$
    ) THEN
        ALTER TABLE sources DROP CONSTRAINT IF EXISTS sources_toc_format_check;
        ALTER TABLE sources ADD CONSTRAINT sources_toc_format_check CHECK (toc_format IN ('llms_txt', 'sphinx', 'html'));
    END IF;
END;
$$;

-- PySpark ayrı bir Sphinx sitesidir. "PySpark ile unit test" demo akışının belgeleri oradadır.
INSERT INTO sources (slug, name, docs_url, toc_format)
VALUES
    ('dbt', 'dbt', 'https://docs.getdbt.com', 'llms_txt'),
    ('spark', 'Apache Spark', 'https://spark.apache.org/docs/latest/', 'html'),
    ('pyspark', 'PySpark', 'https://spark.apache.org/docs/latest/api/python/', 'sphinx'),
    ('airflow', 'Apache Airflow', 'https://airflow.apache.org/docs/apache-airflow/stable/', 'sphinx'),
    ('dokuders', 'dokuders', 'https://dokuders.cemalcici.com/latest/tr/llms.txt', 'llms_txt'),
    ('github-actions', 'GitHub Actions', 'https://docs.github.com/en/actions/', 'html'),
    ('kafka', 'Apache Kafka', 'https://kafka.apache.org/44/', 'html'),
    ('langchain', 'LangChain', 'https://docs.langchain.com/oss/python/langchain', 'llms_txt'),
    ('langgraph', 'LangGraph', 'https://docs.langchain.com/oss/python/langgraph', 'llms_txt'),
    ('deepagents', 'Deep Agents', 'https://docs.langchain.com/oss/python/deepagents', 'llms_txt'),
    ('fastapi', 'FastAPI', 'https://fastapi.tiangolo.com/', 'html'),
    ('fastmcp', 'FastMCP', 'https://gofastmcp.com', 'llms_txt'),
    ('jinja', 'Jinja', 'https://jinja.palletsprojects.com/en/stable/', 'sphinx')
-- F04 adres ve adapter düzeltmelerini mevcut kaynak kimliklerini koruyarak uygula.
ON CONFLICT (slug) DO UPDATE SET
    name = EXCLUDED.name,
    docs_url = EXCLUDED.docs_url,
    toc_format = EXCLUDED.toc_format;

-- Sahip kimliğini ve ona bağlı mevcut kurs, rota ve Store alanlarını koru.
CREATE TABLE IF NOT EXISTS learners (
    id serial PRIMARY KEY,
    kind text NOT NULL CHECK (kind = 'owner'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- F17: Eski ziyaretçilerin Store alanları SQL ilişkisine bağlı değildir.
-- Öğrenci satırlarını silmeden önce bu iki ad alanını kimlik üzerinden temizle.
DO $$
BEGIN
    IF to_regclass(format('%I.store', current_schema())) IS NOT NULL THEN
        DELETE FROM store USING learners
        WHERE learners.kind <> 'owner'
          AND store.prefix IN ('learner.' || learners.id, 'learner.' || learners.id || '.memories');
    END IF;
END;
$$;

-- F17: Bağlı kurslar, rotalar ve olaylar yabancı anahtarlarla birlikte silinir.
DELETE FROM learners WHERE kind = 'visitor';

-- Eski tür kısıtını yeni kurulumdakiyle eşitle. Yeni şemada bu dal çalışmaz.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'learners' AND column_name = 'session_hash'
    ) THEN
        ALTER TABLE learners DROP CONSTRAINT IF EXISTS learners_kind_check;
        ALTER TABLE learners ADD CONSTRAINT learners_kind_check CHECK (kind = 'owner');
    END IF;
END;
$$;
ALTER TABLE learners DROP CONSTRAINT IF EXISTS learners_session_hash_check;
ALTER TABLE learners DROP COLUMN IF EXISTS session_hash;
ALTER TABLE learners DROP COLUMN IF EXISTS last_seen_at;

CREATE UNIQUE INDEX IF NOT EXISTS learners_owner_idx ON learners ((kind)) WHERE kind = 'owner';
INSERT INTO learners (kind)
SELECT 'owner' WHERE NOT EXISTS (SELECT 1 FROM learners WHERE kind = 'owner')
ON CONFLICT DO NOTHING;

-- Görüşme ve bekleyen öneri checkpoint'te, yalnız onaylı rota bu tabloda kalır.
CREATE TABLE IF NOT EXISTS learning_paths (
    id serial PRIMARY KEY,
    learner_id int NOT NULL REFERENCES learners(id) ON DELETE CASCADE,
    thread_id text UNIQUE NOT NULL,
    status text NOT NULL DEFAULT 'grilling' CHECK (status IN ('grilling', 'proposal', 'active', 'done', 'error')),
    title text NOT NULL,
    goal text NOT NULL,
    path jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS learning_paths_learner_idx ON learning_paths (learner_id, id);

-- Öğrencinin hedefini ve kursun yaşam döngüsünü saklar. Thread ve embedding
-- modeli kursa bağlanır ki görüşme sürdürülebilsin ve doğru koleksiyon aransın.
CREATE TABLE IF NOT EXISTS courses (
    id serial PRIMARY KEY,
    title text NOT NULL,
    goal text NOT NULL,
    level text,
    source_id int REFERENCES sources(id) ON DELETE RESTRICT,
    status text NOT NULL DEFAULT 'grilling'
        CHECK (status IN ('grilling', 'awaiting_approval', 'active', 'completed')),
    thread_id text UNIQUE NOT NULL,
    embedding_model text NOT NULL,
    scope_report jsonb,
    brief jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Kaynak grilling sırasında keşfedilebilir; brief daha eski kursta henüz bulunmayabilir.
ALTER TABLE courses ALTER COLUMN source_id DROP NOT NULL;
ALTER TABLE courses ADD COLUMN IF NOT EXISTS brief jsonb;
ALTER TABLE courses ADD COLUMN IF NOT EXISTS grilling_runner text;
ALTER TABLE courses ADD COLUMN IF NOT EXISTS design_attempt int NOT NULL DEFAULT 0;
-- Aynı aşama için eşzamanlı başlangıçlarda ikinci bir kurs satırı oluşamaz.
ALTER TABLE courses ADD COLUMN IF NOT EXISTS path_id int REFERENCES learning_paths(id) ON DELETE SET NULL;
ALTER TABLE courses ADD COLUMN IF NOT EXISTS path_stage int CHECK (path_stage BETWEEN 0 AND 5);
CREATE UNIQUE INDEX IF NOT EXISTS courses_path_stage_idx ON courses (path_id, path_stage) WHERE path_id IS NOT NULL;
-- Eski müfredatlar için NULL korunur ve kurs ağacında boş liste olarak okunur.
ALTER TABLE courses ADD COLUMN IF NOT EXISTS deferred_topics jsonb;

-- Eski kursları mevcut sahip kimliğine bağla, kurulu kimlikleri koru.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'courses'
          AND column_name = 'learner_id' AND is_nullable = 'NO'
    ) THEN
        ALTER TABLE courses ADD COLUMN IF NOT EXISTS learner_id int REFERENCES learners(id) ON DELETE CASCADE;
        UPDATE courses SET learner_id = (SELECT id FROM learners WHERE kind = 'owner') WHERE learner_id IS NULL;
        ALTER TABLE courses ALTER COLUMN learner_id SET NOT NULL;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'courses' AND column_name = 'llm_model'
    ) THEN
        ALTER TABLE courses ADD COLUMN llm_model text;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'courses' AND column_name = 'is_showcase'
    ) THEN
        ALTER TABLE courses ADD COLUMN is_showcase boolean NOT NULL DEFAULT false;
    END IF;
END;
$$;
CREATE INDEX IF NOT EXISTS courses_learner_idx ON courses (learner_id);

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

ALTER TABLE lessons ADD COLUMN IF NOT EXISTS generation_error text;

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
-- Aynı İngilizce terimin harf büyüklüğü farkıyla yeniden eklenmesini engelle.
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
-- F10 öncesinde bekleyen cevaplar öğrenci isteğiyle yeniden değerlendirilebilir.
ALTER TABLE exercise_submissions ADD COLUMN IF NOT EXISTS evaluation_status text NOT NULL DEFAULT 'failed'
    CHECK (evaluation_status IN ('pending', 'done', 'failed'));
UPDATE exercise_submissions SET evaluation_status = 'done'
WHERE verdict IS NOT NULL AND evaluation_status <> 'done';
ALTER TABLE exercise_submissions ALTER COLUMN evaluation_status SET DEFAULT 'pending';

-- Öğrenme günlüğü yalnız eklenir. Repository'de bu tablo için UPDATE veya DELETE işlevi yoktur.
-- Kurs veya ders silinse de olayın içeriği ve öğrenciye ait kanıt korunur.
CREATE TABLE IF NOT EXISTS learning_events (
    id bigserial PRIMARY KEY,
    course_id int NULL REFERENCES courses(id) ON DELETE SET NULL,
    lesson_id int NULL REFERENCES lessons(id) ON DELETE SET NULL,
    kind text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS learning_events_course_idx ON learning_events (course_id);
-- Kurs silinince aynı statement hem course_id hem lesson_id için SET NULL çalıştırır;
-- lesson_id kontrolü anında yapılırsa silinmekte olan derse takılır. Kontrol commit'e ertelenir.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'learning_events'::regclass AND conname = 'learning_events_lesson_id_fkey'
          AND NOT (condeferrable AND condeferred)
    ) THEN
        ALTER TABLE learning_events ALTER CONSTRAINT learning_events_lesson_id_fkey DEFERRABLE INITIALLY DEFERRED;
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'learning_events'::regclass AND conname = 'learning_events_course_id_fkey'
          AND NOT (condeferrable AND condeferred)
    ) THEN
        ALTER TABLE learning_events ALTER CONSTRAINT learning_events_course_id_fkey DEFERRABLE INITIALLY DEFERRED;
    END IF;
END;
$$;

-- Önceki sürümdeki olayları mevcut sahip kimliğine bağla.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'learning_events'
          AND column_name = 'learner_id' AND is_nullable = 'NO'
    ) THEN
        ALTER TABLE learning_events ADD COLUMN IF NOT EXISTS learner_id int REFERENCES learners(id) ON DELETE CASCADE;
        UPDATE learning_events
        SET learner_id = (SELECT id FROM learners WHERE kind = 'owner')
        WHERE learner_id IS NULL;
        ALTER TABLE learning_events ALTER COLUMN learner_id SET NOT NULL;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'learning_events'::regclass AND conname = 'learning_events_kind_check'
          AND convalidated
          AND pg_get_constraintdef(oid) =
              $check$CHECK ((kind = ANY (ARRAY['course_requested'::text, 'grilling_answer'::text, 'quiz_attempt'::text, 'exercise_feedback'::text, 'chat_question'::text, 'lesson_completed'::text, 'learner_correction'::text, 'background_imported'::text, 'curriculum_decision'::text, 'code_prediction'::text])))$check$
    ) THEN
        ALTER TABLE learning_events DROP CONSTRAINT IF EXISTS learning_events_kind_check;
        ALTER TABLE learning_events ADD CONSTRAINT learning_events_kind_check CHECK (kind IN (
            'course_requested', 'grilling_answer', 'quiz_attempt', 'exercise_feedback',
            'chat_question', 'lesson_completed', 'learner_correction', 'background_imported', 'curriculum_decision', 'code_prediction'
        ));
    END IF;
END;
$$;
CREATE INDEX IF NOT EXISTS learning_events_learner_id_idx ON learning_events (learner_id, id);

-- Kurs sonradan silinse de denemenin doküman kaynağını koru.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'learning_events' AND column_name = 'source_slug'
    ) THEN
        ALTER TABLE learning_events ADD COLUMN source_slug text;
        UPDATE learning_events AS events
        SET source_slug = sources.slug
        FROM courses JOIN sources ON sources.id = courses.source_id
        WHERE events.course_id = courses.id AND events.learner_id = courses.learner_id
          AND events.kind IN ('quiz_attempt', 'exercise_feedback');
    END IF;
END;
$$;

-- Quiz ve değerlendirici bitiş yarışında her ders için tek yansıtma işi ayrılır.
ALTER TABLE lessons
    ADD COLUMN IF NOT EXISTS reflection_claimed boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS reflection_finished boolean NOT NULL DEFAULT false;

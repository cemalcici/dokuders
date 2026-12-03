"""F17 sahip kimliğini, vitrin işlemlerini ve arşiv göçünü sınar."""

import asyncio
import os
from contextlib import nullcontext
from types import SimpleNamespace

import psycopg
import pytest
from conftest import require_test_dsn
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_repo import conn as conn
from test_repo import curriculum as curriculum
from test_repo import make_course, make_lesson
from test_repo import test_schema as test_schema

from dokuders import config, db
from dokuders.api import learner, showcase
from dokuders.api.main import app, create_api
from dokuders.db import repo


@pytest.mark.parametrize("key", [None, "0123456789abcdef", "0123456789abcdef0123456789abcde", "0123456789a" * 6])
def test_start_requires_strong_owner_key(monkeypatch, key):
    """Eksik, kısa veya çeşitliliği yetersiz parola açılışı başlamadan durdurur."""
    if key is None:
        monkeypatch.delenv("OWNER_KEY", raising=False)
    else:
        monkeypatch.setenv("OWNER_KEY", key)
    with pytest.raises(RuntimeError, match="openssl rand -hex 32"):
        with TestClient(app):
            pytest.fail("API geçersiz sahip anahtarıyla açıldı.")


def test_openrouter_missing_leaves_api_running(monkeypatch, caplog):
    """Sağlayıcı anahtarı olmadan vitrin sunulabilir ve günlükte tek uyarı görünür."""
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("PG_DSN", raising=False)
    monkeypatch.setenv("OWNER_KEY", "0123456789abcdef" * 4)
    monkeypatch.setattr("dokuders.api.main.setup_tracing", lambda: None)
    with TestClient(create_api()):
        assert caplog.text.count("OPENROUTER_API_KEY tanımlı değil") == 1


@pytest.fixture
def budget(monkeypatch):
    """Kimlik ve quiz sayaçlarını sabit bir dakikada her test için sıfırlar."""
    monkeypatch.setattr(learner, "_limits", {})
    monkeypatch.setattr(learner, "_limit_minute", -1)
    monkeypatch.setattr(learner, "monotonic", lambda: 160)


def test_personal_routes_require_owner_header(owner_key, budget, monkeypatch):
    """Yanlış anahtarlar iş parçacığında gecikir, dolu bütçe doğru anahtarı etkilemez."""
    tree = {"title": "Kurs", "goal": "Hedef", "scope_report": None, "deferred": [],
            "is_showcase": False, "modules": [], "glossary": []}
    connection = object()
    delays = []

    def record_delay(seconds):
        """Gerçek bekleme yerine süreyi kaydeder ve event loop dışında olduğumuzu doğrular."""
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        delays.append(seconds)

    monkeypatch.setattr(learner, "sleep", record_delay)
    monkeypatch.setenv("PG_DSN", "test")
    monkeypatch.setattr(learner.psycopg, "connect", lambda *a, **kw: nullcontext(connection))
    monkeypatch.setattr(repo, "get_owner_id", lambda conn: 1)
    monkeypatch.setattr(repo, "get_course_tree", lambda *a: tree)
    client = TestClient(create_api())
    for url in ("/courses/1", "/courses/1/lessons/4", "/paths", "/learner/profile"):
        assert client.get(url).status_code == 401
    assert client.post("/courses/1/showcase", json={"flag": True}).status_code == 401
    for _ in range(20):
        assert client.get("/courses/1", headers={"X-Owner-Key": b"yanlis"}).status_code == 401
    assert client.get("/courses/1", headers={"X-Owner-Key": b"yanlis"}).status_code == 429
    response = client.get("/courses/1", headers={"X-Owner-Key": owner_key})
    assert response.status_code == 200 and response.json()["is_showcase"] is False
    assert delays == [0.5] * 21


def test_resolve_owner_uses_server_key_and_optional_ui_model(owner_key, monkeypatch):
    """Arayüzün model seçimini doğrular ve sağlayıcı anahtarını sunucudan alır."""
    monkeypatch.setenv("PG_DSN", "test")
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "server-secret")
    monkeypatch.setattr(learner.psycopg, "connect", lambda *a: nullcontext(object()))
    monkeypatch.setattr(repo, "get_owner_id", lambda conn: 7)
    ctx = learner.resolve_learner(supplied_owner_key=owner_key, model=config.ALLOWED_LLMS[-1])
    assert (ctx.learner_id, ctx.llm_model) == (7, config.ALLOWED_LLMS[-1])
    assert ctx.api_key == "server-secret" and ctx.api_key not in repr(ctx)
    with pytest.raises(learner.HTTPException) as error:
        learner.resolve_learner(supplied_owner_key=owner_key, model="bilinmeyen")
    assert error.value.status_code == 400


def test_quiz_read_only_query_and_global_budget(budget, monkeypatch):
    """Quiz yalnız yayın sorgusu çalıştırır ve açıklamayı seçilen şıktan alır."""
    from test_f09 import lesson_data

    data = lesson_data()
    data["blocks"][1]["options"][0]["explanation"] = "İlk şıkkın gerekçesi."
    data["blocks"][1]["options"][1]["explanation"] = "İkinci şıkkın gerekçesi."
    calls = []

    def execute(query, params):
        """Repo'nun gerçek sorgusunu yakalar ve yayımdaki dersin içeriğini döndürür."""
        calls.append(query)
        assert params == (4, 2, 2)
        return SimpleNamespace(fetchone=lambda: {"content": data})

    cursor = SimpleNamespace(execute=execute)
    db_connection = SimpleNamespace(cursor=lambda **kw: nullcontext(cursor))
    monkeypatch.setattr(showcase, "get_pg_dsn", lambda: "test")
    monkeypatch.setattr(showcase.psycopg, "connect", lambda *a: nullcontext(db_connection))
    client = TestClient(create_api())
    url = "/showcase/2/lessons/4/quiz"
    expected = data["blocks"][1]["options"]
    for option in (0, 1):
        result = client.post(url, json={"block_index": 1, "option": option})
        assert result.status_code == 200
        assert result.json() == {"is_correct": option == 0, "explanation": expected[option]["explanation"]}
    assert client.post(url, json={"block_index": 0, "option": 0}).status_code == 422
    assert client.post(url, json={"block_index": 1, "option": 99}).status_code == 422
    for _ in range(116):
        showcase.check_showcase_quiz(2, 4, 1, 0)
    assert client.post(url, json={"block_index": 1, "option": 0}).status_code == 429
    assert len(calls) == 120
    assert all(query.strip().startswith("SELECT") and "courses.is_showcase" in query for query in calls)


def test_showcase_negative_cache_expires(budget, monkeypatch):
    """Bulunamayan kurs ve ders için 30 saniye boyunca aynı sorguyu tekrarlamaz."""
    now = [0]
    calls = []

    def connect(*args):
        """Bağlantının önbellek kilidinin dışında ve yalnız gerektiğinde açıldığını sınar."""
        assert not showcase._public_cache_lock.locked()
        calls.append(True)
        return nullcontext()

    def missing_lesson(*args, **kwargs):
        """Yayında olmayan ders için gerçek repo çağrısının yokluk sonucunu taklit eder."""
        raise LookupError

    monkeypatch.setattr(showcase, "_public_cache", {})
    monkeypatch.setattr(showcase, "monotonic", lambda: now[0])
    monkeypatch.setattr(showcase, "get_pg_dsn", lambda: "test")
    monkeypatch.setattr(showcase.psycopg, "connect", connect)
    monkeypatch.setattr(repo, "list_showcase_courses", lambda *args, **kwargs: [])
    monkeypatch.setattr(repo, "get_showcase_lesson", missing_lesson)
    client = TestClient(create_api())
    for elapsed, count in ((0, 2), (29, 2), (30, 4)):
        now[0] = elapsed
        assert client.get("/showcase/9").status_code == 404
        assert client.get("/showcase/9/lessons/1").status_code == 404
        assert len(calls) == count


def test_showcase_get_routes_share_global_budget(budget, monkeypatch):
    """Liste, kurs ve ders GET'leri önbellek isabetlerinde de aynı bütçeyi tüketir."""
    monkeypatch.setattr(showcase, "_public_cache", {})
    monkeypatch.setattr(showcase, "get_pg_dsn", lambda: "test")
    monkeypatch.setattr(showcase.psycopg, "connect", lambda *args: nullcontext())
    monkeypatch.setattr(repo, "list_showcase_courses", lambda *args, **kwargs: [{"id": 9}])
    monkeypatch.setattr(repo, "get_showcase_lesson", lambda *args, **kwargs: {"title": "Ders"})
    client = TestClient(create_api())
    for _ in range(598):
        assert showcase.list_showcase_courses() == [{"id": 9}]
    assert client.get("/showcase/9").status_code == 200
    assert client.get("/showcase/9/lessons/1").status_code == 200
    for url in ("/showcase", "/showcase/9", "/showcase/9/lessons/1"):
        assert client.get(url).status_code == 429
    monkeypatch.setattr(learner, "monotonic", lambda: 220)
    assert client.get("/showcase").status_code == 200


def test_showcase_inflight_read_cannot_restore_unpublished_cache(budget, monkeypatch):
    """Yayın kaldırılırken sürmekte olan okuma eski sonucu tekrar önbelleğe koyamaz."""
    ctx = learner.LearnerContext(1, "owner", "test", "")
    published = True

    def unpublish(*args):
        """Yayın güncellemesi commit edildiğinde sonraki okumalar kursu görmez."""
        nonlocal published
        published = False

    def load(*args, **kwargs):
        """Okumanın eski sonucunu tutarken yayından kaldırmayı araya sokar."""
        assert not showcase._public_cache_lock.locked()
        if published:
            showcase.set_course_showcase(ctx, 9, False)
            return [{"id": 9}]
        return []

    monkeypatch.setattr(showcase, "_public_cache", {})
    monkeypatch.setattr(showcase, "get_pg_dsn", lambda: "test")
    monkeypatch.setattr(showcase.psycopg, "connect", lambda *args: nullcontext())
    monkeypatch.setattr(repo, "list_showcase_courses", load)
    monkeypatch.setattr(repo, "set_showcase", unpublish)
    client = TestClient(create_api())
    client.get("/showcase/9")
    assert client.get("/showcase/9").status_code == 404


def test_set_showcase_clears_warmed_public_views(conn, curriculum, owner_key, budget, monkeypatch):
    """Gerçek SQL üzerinde yayın görünürlüğünü ve quiz sırasında satır sayısını sınar."""
    owner_id = repo.get_owner_id(conn)
    course_id = make_course(conn, owner_id, curriculum)
    lesson_id = make_lesson(conn, owner_id, course_id)
    another = make_course(conn, owner_id, curriculum)
    monkeypatch.setenv("PG_DSN", "test")
    monkeypatch.setattr(learner.psycopg, "connect", lambda *a, **kw: nullcontext(conn))
    monkeypatch.setattr(showcase, "_public_cache", {})
    client = TestClient(create_api())
    headers = {"X-Owner-Key": owner_key}
    course_url = f"/courses/{course_id}"
    public_url = f"/showcase/{course_id}"
    lesson_url = f"{public_url}/lessons/{lesson_id}"
    quiz = {"block_index": 1, "option": 0}

    assert client.post(f"{lesson_url}/quiz", json=quiz).status_code == 404
    assert client.get(public_url).status_code == client.get(lesson_url).status_code == 404
    assert course_id not in {item["id"] for item in client.get("/showcase").json()}
    assert client.post(f"{course_url}/showcase", json={"flag": True}, headers=headers).json() == {"is_showcase": True}
    assert client.get(course_url, headers=headers).json()["is_showcase"] is True
    assert course_id in {item["id"] for item in client.get("/showcase").json()}
    assert client.get(public_url).status_code == 200
    public = client.get(lesson_url).json()
    assert "correct_option" not in public["blocks"][1]
    assert all(set(option) == {"text"} for option in public["blocks"][1]["options"])

    counts = """SELECT (SELECT count(*) FROM learning_events) AS events,
                       (SELECT count(*) FROM progress) AS progress,
                       (SELECT count(*) FROM quiz_attempts) AS attempts"""
    before = conn.execute(counts).fetchone()
    assert client.post(f"{lesson_url}/quiz", json=quiz).json() == {"is_correct": True, "explanation": "Doğru."}
    assert client.post(f"{lesson_url}/quiz", json=quiz | {"option": 1}).json() == {
        "is_correct": False, "explanation": "Çıktı girdiden elde edilir.",
    }
    assert conn.execute(counts).fetchone() == before
    assert client.get(lesson_url).json() == public
    assert client.post(f"/showcase/{another}/lessons/{lesson_id}/quiz", json=quiz).status_code == 404

    assert client.post(f"{course_url}/showcase", json={"flag": False}).status_code == 401
    assert client.post(f"{course_url}/showcase", json={"flag": False}, headers=headers).json() == {"is_showcase": False}
    assert client.get(course_url, headers=headers).json()["is_showcase"] is False
    assert course_id not in {item["id"] for item in client.get("/showcase").json()}
    assert client.get(public_url).status_code == client.get(lesson_url).status_code == 404
    assert client.post(f"{lesson_url}/quiz", json=quiz).status_code == 404


def test_f12_archive_preserves_owner_data(monkeypatch):
    """Yerel F12 arşivi kopyasında iki göçten önce ve sonra aynı sahip verisini okur.

    F17_DEMO_PG_DSN, eski arşivin yüklü olduğu ayrı test veritabanına gider.
    SQL değişiklikleri test sonunda geri alınır.
    """
    dsn = os.getenv("F17_DEMO_PG_DSN")
    if not dsn:
        pytest.skip("F12 arşivi için F17_DEMO_PG_DSN tanımlı değil")
    require_test_dsn(dsn)

    with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=2) as connection:
        owner = repo.get_owner_id(connection)

        def snapshot():
            """Eski şemada da bulunan alanları ve varsa rota kayıtlarını karşılaştırır."""
            course = connection.execute(
                """SELECT id, learner_id, title, goal, brief, scope_report, is_showcase
                   FROM courses WHERE id = 2395 AND learner_id = %s""", (owner,),
            ).fetchone()
            contents = connection.execute(
                """SELECT lessons.id, lessons.content, lessons.adaptation_note
                   FROM lessons JOIN modules ON modules.id = lessons.module_id
                   WHERE modules.course_id = 2395 AND lessons.status = 'ready'
                   ORDER BY modules.position, lessons.position""",
            ).fetchall()
            events = connection.execute(
                "SELECT * FROM learning_events WHERE learner_id = %s ORDER BY id", (owner,),
            ).fetchall()
            store = connection.execute(
                "SELECT * FROM store WHERE prefix IN (%s, %s) ORDER BY prefix, key",
                (f"learner.{owner}", f"learner.{owner}.memories"),
            ).fetchall()
            routes = repo.get_learning_paths(connection, owner) if connection.execute(
                "SELECT to_regclass('learning_paths') AS table_name",
            ).fetchone()["table_name"] else []
            return course, contents, events, store, routes

        before = snapshot()
        assert before[1] and before[2] and before[3]
        assert "dbt" in before[0]["title"]
        monkeypatch.setattr(db, "psycopg", SimpleNamespace(connect=lambda *a, **kw: nullcontext(connection)))
        try:
            db.apply_schema(dsn)
            db.apply_schema(dsn)
            assert repo.get_owner_id(connection) == owner
            assert snapshot() == before
            assert repo.get_course_tree(connection, owner, 2395)["title"] == before[0]["title"]
            for lesson in before[1]:
                assert repo.get_lesson_content(connection, owner, lesson["id"]).title == lesson["content"]["title"]
        finally:
            connection.rollback()


def test_f17_schema_keeps_owner_and_cascades_legacy_rows(conn, curriculum):
    """Eski oturum satırları ve Store alanları temizlenirken aynı sahip verisi kalır."""
    owner = repo.get_owner_id(conn)
    course = make_course(conn, owner, curriculum)
    lesson = make_lesson(conn, owner, course)
    path = repo.create_learning_path(conn, owner, "Kalıcı rota", "f17-owner-path")
    repo.record_chat_question(conn, owner, lesson, "Kalıcı olay")
    conn.execute("CREATE TABLE store (prefix text, key text, value jsonb, PRIMARY KEY (prefix, key))")

    # Eski kısıtı ve sütunları canlandır, F17'nin hedeflediği türü ekle.
    conn.execute("ALTER TABLE learners DROP CONSTRAINT learners_kind_check")
    conn.execute("ALTER TABLE learners ADD COLUMN session_hash text UNIQUE, ADD COLUMN last_seen_at timestamptz")
    retired = conn.execute(
        "INSERT INTO learners (kind, session_hash) VALUES (%s, 'f17-test') RETURNING id",
        ("visitor",),  # F17 göçünün temizlediği eski kimlik türü.
    ).fetchone()["id"]
    retired_course = make_course(conn, retired, curriculum)
    retired_path = repo.create_learning_path(conn, retired, "Eski rota", "f17-old-path")
    owner_prefix = f"learner.{owner}"
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO store (prefix, key, value) VALUES (%s, %s, %s)",
            [(owner_prefix, "model", Jsonb({"last_event_id": 1})),
             (f"learner.{retired}", "model", Jsonb({})),
             (f"learner.{retired}.memories", "/ogretme-notlari.md", Jsonb({}))],
        )
    before = (repo.get_course_tree(conn, owner, course), repo.get_lesson_content(conn, owner, lesson),
              repo.events_since(conn, owner, 0), repo.get_learning_paths(conn, owner, path))

    # Eski veritabanında bu olaylar göçten önce commit edilmiş olur.
    conn.commit()
    db.apply_schema(os.environ["TEST_PG_DSN"])
    db.apply_schema(os.environ["TEST_PG_DSN"])

    assert repo.get_owner_id(conn) == owner
    assert (repo.get_course_tree(conn, owner, course), repo.get_lesson_content(conn, owner, lesson),
            repo.events_since(conn, owner, 0), repo.get_learning_paths(conn, owner, path)) == before
    assert conn.execute("SELECT id FROM learners WHERE id = %s", (retired,)).fetchone() is None
    assert repo.events_since(conn, retired, 0) == []
    with pytest.raises(LookupError):
        repo.get_course_tree(conn, retired, retired_course)
    with pytest.raises(LookupError):
        repo.get_learning_paths(conn, retired, retired_path)
    assert conn.execute("SELECT prefix, value FROM store").fetchall() == [
        {"prefix": owner_prefix, "value": {"last_event_id": 1}},
    ]
    assert "session_hash" not in conn.execute("SELECT * FROM learners WHERE id = %s", (owner,)).fetchone()

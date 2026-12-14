"""Ders ve müfredat şemalarının doğrulamasını ve öğrenci görünümünü sınar."""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from dokuders.learners import BackgroundSummary
from dokuders.lessons.schemas import (
    CourseBrief,
    Curriculum,
    ExerciseFeedback,
    LessonContent,
    ScopeReport,
    public_view,
)
from dokuders.memory import ProfileUpdate


@pytest.fixture
def lesson_data():
    """Dört blok türünü ve kaynaklarını içeren geçerli bir ders verisi döndürür."""
    sources = [{"url": "https://docs.example.org", "heading": "Testler > Birim testleri"}]
    return {
        "title": "Birim testleri", "summary": "Test verisi hazırlama",
        "blocks": [
            {"type": "explanation", "markdown": "Bir test yaz.", "sources": sources},
            {
                "type": "quiz", "question": "Hangisi test girdisidir?", "correct_option": 0, "concepts": ["Fixture"],
                "options": [
                    {"text": "Girdi", "explanation": "Test girdisi budur."},
                    {"text": "Çıktı", "explanation": "Çıktı karşılaştırılır."},
                ],
                "sources": sources,
            },
            {
                "type": "code", "language": "python", "code": "print(1)",
                "predict_prompt": "Ne yazdırır?", "explanation": "1 yazdırır.", "concepts": ["Fixture"], "sources": sources,
            },
            {"type": "exercise", "prompt": "Bir örnek yaz.", "rubric": "Girdi ekle.", "concepts": ["Fixture"], "sources": sources},
        ],
    }


def test_lesson_json_round_trip(lesson_data):
    """Dört blok türünün JSON üzerinden kayıpsız dönüp geldiğini doğrular."""
    content = LessonContent.model_validate(lesson_data)
    assert LessonContent.model_validate_json(content.model_dump_json()) == content


@pytest.mark.parametrize("case", ["option_index", "one_option", "six_options", "sources", "first_block", "empty"])
def test_invalid_lesson(lesson_data, case):
    """Ders kurallarını tek tek bozarak her ihlalin reddedildiğini doğrular.

    Geçerli örnekten tek bir sapma üretmek, başka bir kuralın asıl hatayı
    gizlemesini önler.

    Args:
        lesson_data: Dört bloklu geçerli ders verisi.
        case: Bozulacak kuralın adı.
    """
    # Her örnekte yalnız bir kuralı boz.
    blocks = lesson_data["blocks"]
    quiz = blocks[1]
    if case == "option_index":
        quiz["correct_option"] = len(quiz["options"])
    elif case == "one_option":
        quiz["options"].pop()
    elif case == "six_options":
        quiz["options"] *= 3
    elif case == "sources":
        blocks[-1]["sources"] = []
    elif case == "first_block":
        blocks.pop(0)
    else:
        blocks.clear()

    # Geçersiz içerik veritabanına ulaşmadan şema tarafından reddedilmeli.
    with pytest.raises(ValidationError):
        LessonContent.model_validate(lesson_data)


def keys_in(value):
    """İç içe liste ve sözlüklerdeki tüm anahtarları dolaşır."""
    if isinstance(value, dict):
        yield from value
        for child in value.values():
            yield from keys_in(child)
    elif isinstance(value, list):
        for child in value:
            yield from keys_in(child)


def test_public_view_hides_answers_and_keeps_content(lesson_data):
    """Öğrenci görünümünden cevapların çıkarıldığını ve modelin korunduğunu doğrular.

    Sonraki deneme ve değerlendirme işlemleri orijinal cevaplara ihtiyaç duyar.

    Args:
        lesson_data: Dört bloklu geçerli ders verisi.
    """
    # Dersin kopyasından yalnız öğrenciye kapalı alanları çıkar.
    content = LessonContent.model_validate(lesson_data)
    expected = deepcopy(lesson_data)
    quiz, code, exercise = expected["blocks"][1:]
    del quiz["correct_option"], code["explanation"], exercise["rubric"]
    for option in quiz["options"]:
        del option["explanation"]

    # İç içe seçenekler dahil, öğrenciye verilen veride cevap alanı kalmasın.
    view = public_view(content)
    assert not {"correct_option", "explanation", "rubric"}.intersection(keys_in(view))
    assert view == expected
    assert content.model_dump() == lesson_data


def glossary_entries(terms):
    """Şema testleri için belirtilen terimlerin sözlük girdilerini kurar."""
    return [{"term": term, "explanation": "Test terimi.", "source_url": None} for term in terms]


@pytest.mark.parametrize("modules", [[], [{"title": "Testler", "summary": "", "page_urls": [], "lessons": []}]])
def test_curriculum_needs_modules_and_lessons(modules):
    """Modülsüz müfredatın ve derssiz modülün reddedildiğini doğrular."""
    with pytest.raises(ValidationError):
        Curriculum(modules=modules, glossary=glossary_entries(["Fixture", "Mock", "Assertion"]))


@pytest.mark.parametrize(("size", "valid"), [(0, False), (2, False), (3, True), (12, True), (13, False)])
def test_curriculum_glossary_size(size, valid):
    """Müfredat sözlüğü üç ile on iki terim içermeli."""
    modules = [{"title": "Testler", "summary": "", "page_urls": [],
                "lessons": [{"title": "Test verisi", "objective": ""}]}]
    glossary = glossary_entries(f"Term {i}" for i in range(size))
    if valid:
        assert len(Curriculum(modules=modules, glossary=glossary).glossary) == size
    else:
        with pytest.raises(ValidationError, match="üç ile on iki"):
            Curriculum(modules=modules, glossary=glossary)


def test_curriculum_rejects_duplicate_glossary_terms():
    """Sözlükte yalnız harf büyüklüğü farklı olan terimlerin reddedildiğini doğrular."""
    modules = [{"title": "Testler", "summary": "", "page_urls": [],
                "lessons": [{"title": "Test verisi", "objective": ""}]}]
    glossary = glossary_entries(["Fixture", "fixture", "Mock"])
    with pytest.raises(ValidationError, match=r"Sözlükte yinelenen terim: fixture"):
        Curriculum(modules=modules, glossary=glossary)


@pytest.mark.parametrize("model", [LessonContent, Curriculum, ProfileUpdate, BackgroundSummary, CourseBrief, ScopeReport, ExerciseFeedback])
def test_provider_schema_omits_unsupported_keywords(model):
    """Sağlayıcının kabul etmediği JSON Schema anahtarlarını iç içe denetler."""
    unsupported = {
        "oneOf", "discriminator", "minItems", "maxItems", "minLength", "maxLength",
        "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    }
    assert not unsupported.intersection(keys_in(model.model_json_schema()))


@pytest.mark.parametrize("block_index", [1, 3])
def test_concepts_are_stripped_deduped_and_required(lesson_data, block_index):
    """Quiz ve alıştırmalar en az bir boş olmayan sözlük terimi ölçmelidir."""
    block = lesson_data["blocks"][block_index]
    block["concepts"] = [" Fixture  ", "Fixture", "", "  ", "Mock"]
    assert LessonContent.model_validate(lesson_data).blocks[block_index].concepts == ["Fixture", "Mock"]
    block["concepts"] = [" "]
    with pytest.raises(ValidationError, match="en az bir kavram"):
        LessonContent.model_validate(lesson_data)
    del block["concepts"]
    with pytest.raises(ValidationError):
        LessonContent.model_validate(lesson_data)


@pytest.mark.parametrize("modules, lessons", [(0, 1), (6, 1), (1, 0), (1, 5)])
def test_curriculum_size(modules, lessons):
    """Müfredatın modül ve ders sınırlarını iki uçta denetler."""
    module = {"title": "Testler", "summary": "", "page_urls": [],
              "lessons": [{"title": "Test verisi", "objective": ""}] * lessons}
    with pytest.raises(ValidationError):
        Curriculum(modules=[module] * modules, glossary=glossary_entries(["Fixture", "Mock", "Assertion"]))


def test_scope_report_requires_evidence():
    """Kanıtsız bir kapsanan konunun rapora girmesini engeller."""
    page = {"section": "", "title": "Testler", "url": "https://docs.example.org/testing"}
    with pytest.raises(ValidationError):
        ScopeReport(covered=[{"topic": "Testler", "pages": [page], "evidence": []}], missing=[], notes="")


def test_explain_errors_names_field_and_reason():
    """Reddedilen araç girdisinde modele alanı ve nedeni söyler."""
    from pydantic import ValidationError

    from dokuders.lessons.schemas import Curriculum, explain_errors

    data = {
        "modules": [{"title": "Modül", "summary": "Özet", "page_urls": ["u"], "lessons": []}],
        "glossary": [{"term": "GİZLİ", "explanation": "a", "source_url": None}],
    }
    with pytest.raises(ValidationError) as failure:
        Curriculum.model_validate(data)
    message = explain_errors("Yeniden gönder.")(failure.value)
    assert message.startswith("Yeniden gönder. ")
    assert "glossary: Sözlük üç ile on iki terim içermeli." in message
    assert "GİZLİ" not in message

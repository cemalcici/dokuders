"""Müfredat ve ders üretimi için Pydantic yapısal çıktı modellerini tanımlar.

OpenRouter üzerinden Claude'a gönderilen JSON Schema sınırlı anahtar desteğine
sahiptir. Sayı ve uzunluk kuralları Python validator'larında çalışır. Düz
Union ve Literal alanları, oneOf ve discriminator üretimini önler. Türkçe
alan açıklamaları, modelin her alanda ne yazacağını belirtir.
"""

import re
from collections.abc import Callable
from typing import Annotated, Literal, Self, Union
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    StrictInt,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)


class SourceRef(BaseModel):
    """Bir iddiayı dayandığı doküman bölümüne bağlar."""

    url: str = Field(description="İddiayı destekleyen doküman sayfasının URL'si.")
    heading: str = Field(description="İddianın dayandığı bölümün tam başlık yolu.")


class ExplanationBlock(BaseModel):
    """Kaynaklara dayanan ders anlatımını taşır."""

    type: Literal["explanation"] = Field(description="Anlatım bloğunun türü: explanation.")
    markdown: str = Field(description="Türkçe anlatım metni. Teknik terimleri İngilizce yaz.")
    sources: list[SourceRef] = Field(description="Anlatımdaki iddiaları destekleyen en az bir doküman bölümü.")


class QuizOption(BaseModel):
    """Bir quiz seçeneğini ve deneme sonrasında gösterilecek gerekçesini taşır."""

    text: str = Field(description="Quiz seçeneğinin öğrenciye gösterilecek metni.")
    explanation: str = Field(description="Bu seçeneğin neden doğru veya yanlış olduğu. Denemeden sonra gösterilir.")


def _validate_concepts(concepts: list[str], info: ValidationInfo) -> list[str]:
    """Terimlerin yazımını koruyarak boşlukları ve tam tekrarları temizler.

    Boş terim listesi, yeni bir değerlendirmeden hakimiyet sinyali
    çıkarılmasını engeller. Eski dersler aynı cevap anahtarıyla okunabilir.

    Args:
        concepts: Ölçülen İngilizce sözlük terimleri.
        info: Doğrulamanın eski bir ders okumasından gelip gelmediği.

    Returns:
        İlk görülme sırasındaki benzersiz terimler.

    Raises:
        ValueError: Yeni blokta boş olmayan terim bulunmazsa.
    """
    # İngilizce terimin sözlükteki yazımını değiştirmeden tekilleştir.
    cleaned = list(dict.fromkeys(term for concept in concepts if (term := concept.strip())))
    # Eski ders okumalarında eksik kavramlar boş listeyle temsil edilir.
    if not cleaned and not (info.context or {}).get("legacy_concepts"):
        raise ValueError("Blok en az bir kavram içermeli.")
    return cleaned


Concepts = Annotated[list[str], AfterValidator(_validate_concepts)]
_CONCEPTS_DESCRIPTION = "Bu sorunun ölçtüğü kavramlar. İngilizce terimleri kurs sözlüğünde geçtiği biçimiyle yaz."


class QuizBlock(BaseModel):
    """Tek doğru seçenekli, kaynaklı bir quiz sorusunu taşır."""

    type: Literal["quiz"] = Field(description="Quiz bloğunun türü: quiz.")
    question: str = Field(description="Öğrenciye sorulacak tek seçimli soru.")
    options: list[QuizOption] = Field(description="İki ile beş arasında quiz seçeneği.")
    correct_option: int = Field(description="Doğru seçeneğin sıfırdan başlayan indeksi.")
    concepts: Concepts = Field(description=_CONCEPTS_DESCRIPTION)
    sources: list[SourceRef] = Field(description="Soruyu ve doğru cevabı destekleyen en az bir doküman bölümü.")

    @model_validator(mode="after")
    def validate_options(self) -> Self:
        """Seçenek sayısını ve doğru seçeneğin indeksini doğrular.

        İndeks seçenek sayısına bağlıdır. İki kural birlikte doğrulanınca
        sonraki quiz işlemleri her zaman geçerli bir doğru seçeneğe erişir.

        Returns:
            Doğrulanmış quiz bloğu.

        Raises:
            ValueError: Seçenek sayısı veya doğru seçenek indeksi geçersizse.
        """
        # Önce seçenek sayısını, sonra o listenin geçerli indekslerini denetle.
        if not 2 <= len(self.options) <= 5:
            raise ValueError("Quiz iki ile beş seçenek içermeli.")
        if not 0 <= self.correct_option < len(self.options):
            raise ValueError("Doğru seçenek indeksi seçeneklerin aralığında olmalı.")
        return self


class CodeBlock(BaseModel):
    """Öğrencinin çalıştırmadan sonucunu tahmin edeceği kodu taşır."""

    type: Literal["code"] = Field(description="Kod bloğunun türü: code.")
    language: str = Field(description="Örnek kodun programlama dili.")
    code: str = Field(description="Öğrencinin okuyacağı örnek kod. Uygulama bu kodu çalıştırmaz.")
    predict_prompt: str = Field(description="Kod çalıştırılmadan önce öğrenciye sorulacak tahmin sorusu.")
    explanation: str = Field(description="Kodun yaptığı iş ve beklenen sonuç. Tahminden sonra gösterilir.")
    concepts: Concepts = Field(description=_CONCEPTS_DESCRIPTION)
    sources: list[SourceRef] = Field(description="Kod ve açıklamayı destekleyen en az bir doküman bölümü.")


class ExerciseBlock(BaseModel):
    """Açık uçlu alıştırmayı ve değerlendiriciye özel ölçütleri taşır."""

    type: Literal["exercise"] = Field(description="Alıştırma bloğunun türü: exercise.")
    prompt: str = Field(description="Öğrencinin açık uçlu olarak cevaplayacağı alıştırma.")
    rubric: str = Field(description="İyi bir cevabın içermesi gerekenler. Yalnız değerlendiriciye verilir.")
    concepts: Concepts = Field(description=_CONCEPTS_DESCRIPTION)
    sources: list[SourceRef] = Field(description="Alıştırmayı ve değerlendirme ölçütlerini destekleyen en az bir doküman bölümü.")


def explain_errors(instruction: str) -> Callable[[ValidationError], str]:
    """Araç girdisi reddedildiğinde modele hangi alanın neden geçersiz olduğunu söyler.

    Yalnız genel uyarı alan model aynı hatayı tekrarlayıp dakikalar harcıyordu.
    Her neden 200 karakterle sınırlıdır; bazı kurallar modelin kendi yazdığı değeri anar.
    """
    def explain(error: ValidationError) -> str:
        """İlk beş hatayı alan yolu ve nedeniyle yazar."""
        reasons = [
            f"{'.'.join(map(str, item['loc']))}: {item['msg'].removeprefix('Value error, ')[:200]}"
            for item in error.errors()[:5]
        ]
        return " ".join([instruction, *reasons])

    return explain


def rubric_lines(rubric: str) -> list[str]:
    """Boş satırları ve metinsiz liste işaretlerini ölçüt saymaz."""
    return [line.strip() for line in rubric.splitlines() if re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip()]


VERDICT_LABELS = {"correct": "Doğru", "partial": "Kısmen", "incorrect": "Yanlış"}


class ExerciseFeedback(BaseModel):
    """Rubrik indekslerini ve öğrenciye yönelik değerlendirmeyi taşır."""

    verdict: Literal["correct", "partial", "incorrect"]
    met: list[StrictInt] = Field(description="Karşılanan ölçütlerin sıfır tabanlı indeksleri.")
    missing: list[StrictInt] = Field(description="Eksik ölçütlerin sıfır tabanlı indeksleri.")
    feedback: str = Field(description="Türkçe, öğrenciye yönelik 2–6 cümle, en fazla 1200 karakter. Rubrik alıntısı ya da alıştırmanın tam çözümünü verme.")
    misconception: str | None = Field(
        description="Cevaptaki somut yanılgıyı açıklayan en fazla 300 karakterlik bir Türkçe cümle ya da null. "
        "Rubrik maddesi ya da çözüm içermesin.",
    )

    @field_validator("feedback")
    @classmethod
    def validate_feedback(cls, value: str) -> str:
        """Geri bildirimin uzunluğunu ve yaklaşık cümle sayısını denetler."""
        if not 1 <= len(value) <= 1200:
            raise ValueError("Geri bildirim 1–1200 karakter olmalı.")
        value = value.strip()
        sentences = re.split(r"""[.!?…]+["'”’»)\]]*(?=\s|$)""", value)
        count = sum(any(char.isalnum() for char in sentence) for sentence in sentences)
        if not 2 <= count <= 6:
            raise ValueError("Geri bildirim 2–6 cümle olmalı.")
        return value

    @field_validator("misconception")
    @classmethod
    def validate_misconception(cls, value: str | None) -> str | None:
        """Yanılgı metnini en fazla 300 karakterle sınırlar."""
        if value is not None and len(value) > 300:
            raise ValueError("Yanılgı en fazla 300 karakter olmalı.")
        return value


Block = Union[ExplanationBlock, QuizBlock, CodeBlock, ExerciseBlock]


class LessonContent(BaseModel):
    """Üretilen dersin başlığını, özetini ve sıralı bloklarını taşır."""

    title: str = Field(description="Dersin başlığı.")
    summary: str = Field(description="Dersin öğrenciye yönelik kısa özeti.")
    blocks: list[Block] = Field(description="Anlatımla başlayan, her biri kaynaklı en az bir ders bloğu.")

    @field_validator("blocks")
    @classmethod
    def validate_blocks(cls, blocks: list[Block]) -> list[Block]:
        """Dersin anlatımla başladığını ve her bloğun kaynak içerdiğini doğrular.

        Öğrenci sorulara geçmeden önce bağlamı görür ve her bloğun dayandığı
        doküman bölümüne ulaşabilir.

        Args:
            blocks: Dersin gösterim sırasındaki blokları.

        Returns:
            Doğrulanmış blok listesi.

        Raises:
            ValueError: Bloklar boşsa, anlatımla başlamıyorsa veya kaynak eksikse.
        """
        # İlk bloğu ancak listenin boş olmadığını doğruladıktan sonra denetle.
        if not blocks or not isinstance(blocks[0], ExplanationBlock):
            raise ValueError("Ders en az bir blok içermeli ve anlatımla başlamalı.")

        # Her blokta en az bir doküman bölümü bulunmalı.
        if any(not block.sources for block in blocks):
            raise ValueError("Her ders bloğu en az bir kaynak içermeli.")
        return blocks


class LessonPlan(BaseModel):
    """Müfredattaki bir dersin başlığını ve öğrenme hedefini taşır."""

    title: str = Field(description="Planlanan dersin başlığı.")
    objective: str = Field(description="Ders sonunda öğrencinin yapabilmesi beklenen iş.")


class ModulePlan(BaseModel):
    """Modülün kapsamını, sayfalarını ve öğrenme sırasındaki derslerini taşır."""

    title: str = Field(description="Modülün başlığı.")
    summary: str = Field(description="Modülün kapsadığı konuların kısa özeti.")
    page_urls: list[str] = Field(description="Onaydan sonra bu modül için çekilecek doküman sayfalarının URL'leri.")
    lessons: list[LessonPlan] = Field(description="Öğrenme sırasına göre bir ile dört ders planı.")

    @field_validator("lessons")
    @classmethod
    def require_lessons(cls, lessons: list[LessonPlan]) -> list[LessonPlan]:
        """Modül başına bir ile dört ders planı ister."""
        if not 1 <= len(lessons) <= 4:
            raise ValueError("Modül bir ile dört ders içermeli.")
        return lessons


class GlossaryEntry(BaseModel):
    """Kurs boyunca kullanılan bir İngilizce teknik terimi açıklar."""

    term: str = Field(description="İngilizce teknik terim.")
    explanation: str = Field(description="Terimin Türkçe açıklaması.")
    source_url: str | None = Field(description="Terimin dokümandaki URL'si. Bilinmiyorsa null yaz.")


def _brief_text(value: str) -> str:
    """Brief ve konu metinlerinde kenar boşluklarını temizler, boş değerleri reddeder."""
    value = value.strip()
    if not value:
        raise ValueError("Metin boş olamaz.")
    return value


BriefText = Annotated[str, AfterValidator(_brief_text)]


class DeferredTopic(BaseModel):
    """Dokümanda bulunan ve sonraki adıma bırakılan konuyu öğrenciye açıklar.

    Kenar boşlukları temizlendikten sonra konu metni kapsam raporundaki
    kayda harfi harfine bağlanır. Öğrenciye gösterilen gerekçe 240 karakteri
    aşmadan konunun neden mevcut müfredata alınmadığını anlatır.
    """

    topic: BriefText = Field(description="Kapsam raporunun covered listesindeki topic metnini harfi harfine kopyala.")
    reason: BriefText = Field(
        description="Konunun neden sonraki adıma kaldığını en çok 240 karakterlik bir Türkçe cümleyle açıkla.",
    )

    @field_validator("reason")
    @classmethod
    def limit_reason_length(cls, reason: str) -> str:
        """Kenar boşlukları temizlenmiş gerekçeyi öğrenciye gösterilecek uzunlukla sınırlar.

        Sınır, modelin kullandığı JSON Schema'ya uzunluk anahtarı eklemeden uygulanır.
        """
        if len(reason) > 240:
            raise ValueError("Erteleme gerekçesi en çok 240 karakter olmalı.")
        return reason


class Curriculum(BaseModel):
    """Onaya sunulacak modülleri, kurs sözlüğünü ve gerekçeli ertelemeleri taşır."""

    modules: list[ModulePlan] = Field(description="Öğrenme sırasına göre bir ile beş modül planı.")
    glossary: list[GlossaryEntry] = Field(description="Kurs boyunca tutarlı kullanılacak üç ile on iki teknik terim.")
    deferred: list[DeferredTopic] = Field(
        default_factory=list,
        description="Hiçbir sayfası modüllerde kullanılmayan her covered konusu için gerekçe yaz. "
        "Modüle alınan konuları ve missing listesindeki konuları buraya ekleme. Erteleme yoksa boş liste ver.",
    )

    @field_validator("modules")
    @classmethod
    def require_modules(cls, modules: list[ModulePlan]) -> list[ModulePlan]:
        """Müfredatta bir ile beş modül planı ister."""
        if not 1 <= len(modules) <= 5:
            raise ValueError("Müfredat bir ile beş modül içermeli.")
        return modules

    @field_validator("glossary")
    @classmethod
    def require_unique_terms(cls, glossary: list[GlossaryEntry]) -> list[GlossaryEntry]:
        """Üç ile on iki terim ister ve büyük küçük harf ayrımı yapmadan tekrarları reddeder."""
        if not 3 <= len(glossary) <= 12:
            raise ValueError("Sözlük üç ile on iki terim içermeli.")
        seen = set()
        for entry in glossary:
            term = entry.term.casefold()
            if term in seen:
                raise ValueError(f"Sözlükte yinelenen terim: {entry.term}")
            seen.add(term)
        return glossary

    @field_validator("deferred")
    @classmethod
    def require_unique_deferred_topics(cls, deferred: list[DeferredTopic]) -> list[DeferredTopic]:
        """Kapsam raporundaki her konu için temizlenmiş adıyla tek erteleme gerekçesi ister.

        Kapsam raporuyla birebir eşleşmeyi korumak için harf büyüklüğünü değiştirmez.
        """
        seen = set()
        for item in deferred:
            if item.topic in seen:
                raise ValueError(f"Aynı konu iki kez ertelenemez. Konu: {item.topic}")
            seen.add(item.topic)
        return deferred


def public_view(content: LessonContent) -> dict:
    """Dersin cevap alanları çıkarılmış öğrenci görünümünü döndürür.

    Arayüz ve sohbet aynı görünümü kullanabildiğinde cevap anahtarı,
    seçenek gerekçeleri, tahmin sonucu ve değerlendirme ölçütleri saklı kalır.
    Ölçülen sözlük terimleri öğrenci görünümünde de kalır.

    Args:
        content: Cevapları da içeren doğrulanmış ders.

    Returns:
        Cevap vermeden önce öğrenciye gösterilebilecek ders sözlüğü.
    """
    # Ayrı bir sözlük üzerinde çalışarak değerlendirme için kullanılan modeli koru.
    view = content.model_dump(mode="json")
    # Cevap alanlarını ilgili bloklardan ve quiz seçeneklerinden çıkar.
    for block in view["blocks"]:
        if block["type"] == "quiz":
            del block["correct_option"]
            for option in block["options"]:
                del option["explanation"]
        elif block["type"] == "code":
            del block["explanation"]
        elif block["type"] == "exercise":
            del block["rubric"]
    return view


class CourseScopeEntry(BaseModel):
    """Dokümanın içindekiler listesinden alınan bir kapsam maddesini taşır."""

    section: str = Field(description="TOC bölüm yolu. Kök sayfalar için boş olabilir.")
    title: BriefText
    url: BriefText

    @field_validator("section")
    @classmethod
    def normalize_section(cls, value: str) -> str:
        """TOC bölüm yolunu kırpar ve kök bölümün boş değerini korur."""
        return value.strip()

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        """Doküman bağlantısını mutlak HTTP veya HTTPS adresleriyle sınırlar."""
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
            raise ValueError("Kapsam maddesi bir doküman URL'si içermeli.")
        return value


class GrillingAnswer(BaseModel):
    """Grilling sırasında sorulan soruyu ve öğrencinin cevabını taşır."""

    question: BriefText
    answer: BriefText


class CourseBrief(BaseModel):
    """Grilling sonunda kaynaklı kapsamı ve seviyenin dayanağını taşır.

    Seviye onaylı öğrenme rotasından alındığında dayanak `path` olur.
    """

    title: BriefText = Field(description="Kısa Türkçe kurs başlığı.")
    goal: BriefText = Field(description="Öğrencinin isteğinin bir veya iki Türkçe cümleyle ifadesi.")
    level: Literal["başlangıç", "orta", "ileri"]
    level_basis: Literal["asked", "background_claim", "learner_model", "path"]
    source_slug: BriefText = Field(description="Kayıtlı doküman kaynağının slug değeri.")
    scope_include: list[CourseScopeEntry] = Field(description="get_toc ile gerçekten görülen en az bir bölüm, başlık ve URL.")
    scope_exclude: list[BriefText] = Field(description="Öğrencinin kapsam dışında bıraktığı konular.")
    not_in_docs: list[BriefText] = Field(description="Öğrencinin istediği ancak dokümanda bulunmayan konular.")
    answers: list[GrillingAnswer] = Field(description="Grilling soruları ve öğrencinin verdiği cevaplar.")

    @field_validator("scope_include")
    @classmethod
    def require_scope(cls, value: list[CourseScopeEntry]) -> list[CourseScopeEntry]:
        """Sağlayıcı şemasına minItems eklemeden en az bir kapsam maddesi ister."""
        if not value:
            raise ValueError("Kurs kapsamına en az bir doküman maddesi ekle.")
        return value


class CoveredTopic(BaseModel):
    """Kapsanan konuyu TOC sayfalarına ve doküman başlıklarına bağlar."""

    topic: BriefText
    pages: list[CourseScopeEntry] = Field(description="get_toc ile görülen dayanak sayfaları.")
    evidence: list[BriefText] = Field(description="TOC veya sayfa başlıklarından aynen alınan kanıt.")

    @model_validator(mode="after")
    def require_support(self) -> Self:
        """Kapsanan konu için en az bir sayfa ve başlık kanıtı ister."""
        if not self.pages or not self.evidence:
            raise ValueError("Kapsanan konu için sayfa ve kanıt gerekli.")
        return self


class MissingTopic(BaseModel):
    """Dokümanda bulunamayan konuyu ve aramanın kapsamını taşır."""

    topic: BriefText
    checked: list[BriefText] = Field(description="Konuyu aramak için incelenen bölüm, sayfa veya başlıklar.")

    @field_validator("checked")
    @classmethod
    def require_checks(cls, checked: list[str]) -> list[str]:
        """Arama kapsamı olmayan eksik konu kaydını reddeder."""
        if not checked:
            raise ValueError("Eksik konu için bakılan yerleri belirt.")
        return checked


class ScopeReport(BaseModel):
    """Öğrencinin istediği konuların dokümandaki karşılığını raporlar."""

    covered: list[CoveredTopic]
    missing: list[MissingTopic]
    notes: str


class PathFocus(CourseScopeEntry):
    """Odak sayfasının TOC bölümünü, başlığını, adresini ve kayıtlı kaynak slug'ını taşır.

    Sayfanın gerçekten görüldüğünü rota aracı çalışmanın checkpoint'inde denetler.
    Kök bölüm için boş bölüm yolu geçerlidir.
    """

    source_slug: str
    title: str
    url: str


class PathStage(BaseModel):
    """Tek kayıtlı kaynakla işlenecek bir kursun hedefini ve sıralamadaki yerini belirtir."""

    title: BriefText
    source_slug: BriefText
    goal: BriefText
    focus: list[PathFocus]
    why_here: BriefText
    skip: bool = False
    skip_reason: BriefText | None = None

    @field_validator("focus")
    @classmethod
    def limit_focus(cls, value: list[PathFocus]) -> list[PathFocus]:
        """Sağlayıcı araç şemasını daraltmadan bir ile altı odak sayfası ister."""
        if not 1 <= len(value) <= 6:
            raise ValueError("Bir aşamada bir ile altı odak sayfası olmalı.")
        return value

    @model_validator(mode="after")
    def explain_skip(self):
        """Öğrenci modeline dayanarak atlanan aşamaya görünür gerekçe ister."""
        if self.skip and self.skip_reason is None:
            raise ValueError("Atlanan aşamanın gerekçesi gerekli.")
        return self


class LearningPath(BaseModel):
    """Ortak hedefi, ön koşul sırasındaki kursları ve gerçek görüşme cevaplarını taşır."""

    title: BriefText
    goal: BriefText
    level: Literal["başlangıç", "orta", "ileri"]
    stages: list[PathStage]
    answers: list[GrillingAnswer]

    @field_validator("stages")
    @classmethod
    def validate_stages(cls, value: list[PathStage]) -> list[PathStage]:
        """Rota uzunluğunu sınırlar ve açılabilecek en az bir kurs bırakır."""
        if not 2 <= len(value) <= 6:
            raise ValueError("Bir rotada iki ile altı aşama olmalı.")
        if all(stage.skip for stage in value):
            raise ValueError("En az bir aşama atlanmamalı.")
        return value

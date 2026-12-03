"""Kurs ajanının kaynak keşfi, soru ve brief araçlarını sunar."""

import asyncio
import json
from typing import Literal

import psycopg
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import ToolMessage
from langgraph.config import get_stream_writer
from langgraph.types import Command, interrupt
from psycopg.rows import dict_row
from pydantic import ValidationError

from dokuders.config import get_pg_dsn
from dokuders.lessons.schemas import CourseBrief, explain_errors
from dokuders.rag.chunking import page_headings
from dokuders.rag.ingest import call_mcp_tool, fetch_page_via_mcp


def list_sources() -> list[dict]:
    """Kayıtlı doküman kaynaklarının slug, ad, kök URL ve TOC biçimini listeler."""
    with psycopg.connect(get_pg_dsn(), row_factory=dict_row) as conn:
        return conn.execute("SELECT slug, name, docs_url, toc_format FROM sources ORDER BY name").fetchall()


@tool
def get_toc(
    url: str, runtime: ToolRuntime, section: str | None = None, query: str | None = None, limit: int = 50,
) -> Command:
    """İçindekiler özetini veya filtreye uyan doküman kayıtlarını getirir.

    Modele gösterilen maddeler mesajlar kısaltılsa da brief doğrulaması için
    kalır. Paralel aramalar kayıtlarını aynı LangGraph durumunda birleştirir.

    Args:
        url: Dokümantasyon kök URL'si.
        runtime: LangGraph'in enjekte ettiği çalışma bağlamı.
        section: Varsa TOC bölüm filtresi.
        query: Varsa başlık ve özet araması.
        limit: Filtreli yanıtta istenen kayıt sayısı.

    Returns:
        Modelin okuyacağı TOC çıktısı ve doğrulanabilir kapsam maddeleri.
    """
    # Modelin ürettiği URL'yi ağ çağrısından önce kayıtlı doküman köküne bağla.
    source = next((item for item in list_sources() if item["docs_url"].rstrip("/") == url.rstrip("/")), None)
    run = runtime.config.get("configurable", {})
    design_source = run.get("design_source")
    fixed_source = design_source or run.get("fixed_source")
    if source is None or (fixed_source is not None and source["slug"] != fixed_source):
        return Command(update={"messages": [ToolMessage(
            name="get_toc", tool_call_id=runtime.tool_call_id, status="error",
            content="list_sources ile bulunan kayıtlı bir docs_url kullan.",
        )]})
    if design_source is not None or run.get("path_run"):
        get_stream_writer()({"stage": "discovery", "text": f"İçindekiler okunuyor: {source['name']}"})
    toc = asyncio.run(call_mcp_tool("get_toc", url=source["docs_url"], section=section, query=query, limit=limit))
    entries = [
        {"source_slug": source["slug"], "section": item["section"].strip(),
         "title": item["title"].strip(), "url": item["url"].strip()}
        for item in toc.get("entries", [])
    ]
    # Yalnız başarılı MCP sonuçlarını brief doğrulamasına kat.
    return Command(update={
        "toc_entries": entries,
        "messages": [ToolMessage(
            name="get_toc", tool_call_id=runtime.tool_call_id,
            content=json.dumps(toc, ensure_ascii=False), artifact=toc,
        )],
    })


@tool
def page_outline(url: str, runtime: ToolRuntime) -> dict | str | Command:
    """Bu görüşmenin TOC çıktısında görülen sayfanın ilk 60 h1–h3 başlığını getirir."""
    entry = next((item for item in runtime.state.get("toc_entries", []) if item["url"] == url), None)
    if entry is None:
        return "Yalnız bu görüşmede get_toc ile görülen sayfa adreslerini kullan."

    if runtime.config.get("configurable", {}).get("design_source") is not None:
        get_stream_writer()({"stage": "discovery", "text": f"Başlıklar okunuyor: {entry['title']}"})
        headings = asyncio.run(call_mcp_tool("page_outline", url=url))["headings"]
        return Command(update={
            "outline_headings_by_url": {url: [item["text"] for item in headings]},
            "messages": [ToolMessage(
                name="page_outline", tool_call_id=runtime.tool_call_id,
                content=json.dumps({"url": url, "title": entry["title"], "headings": headings}, ensure_ascii=False),
            )],
        })

    headings = page_headings(asyncio.run(fetch_page_via_mcp(url)))
    return {"url": url, "title": entry["title"], "headings": headings}


@tool
def ask_learner(
    question: str, options: list[str], suggested: int, why: str,
    stage: Literal["intent", "scope"], runtime: ToolRuntime,
) -> str | Command:
    """Öğrenciye bir soru sorar ve seçenek ya da serbest metin cevabını bekler.

    Sayaç yalnız cevaplanmış kesintilerden sonra ilerler. LangGraph aynı
    tool'u resume sırasında yeniden başlattığında soru numarası değişmez.
    Kurs kaydından bağlanan rota kimliği varsa üçüncü soru kesinti açmadan
    reddedilir. Genel güvenlik sınırı sekiz sorudur.

    Args:
        question: Öğrenciye gösterilecek Türkçe soru.
        options: İki ile dört arasında cevap seçeneği.
        suggested: Önerilen seçeneğin sıfır tabanlı indeksi.
        why: Sorunun tek cümlelik Türkçe gerekçesi.
        stage: Niyet veya kapsam aşaması.
        runtime: LangGraph'in enjekte ettiği durum ve tool çağrısı.

    Returns:
        Geçersiz çağrıda düzeltme mesajı, cevapta sayaç ve cevap mesajı.
    """
    number = runtime.state.get("question_count", 0) + 1
    if number > 2 and runtime.config.get("configurable", {}).get("path_id") is not None:
        return "Rota aşamasında iki soru sınırı doldu; eldeki cevaplarla brief'i bitir."

    # Kesintiden önce hataları modele bildir ki aynı soruyu düzeltebilsin.
    if not 2 <= len(options) <= 4 or not 0 <= suggested < len(options):
        return "İki ile dört seçenek ver ve öneri için geçerli bir indeks seç."
    if not all(value.strip() for value in [question, why, *options]) or any(len(item) > 500 for item in options):
        return "Soruyu, gerekçeyi ve en fazla 500 karakterlik seçenekleri boş bırakma."

    # Güvenlik sınırı, gerçek soru sınırı SKILL.md içinde.
    if number > 8:
        return "Sekiz soruluk güvenlik sınırı doldu. Eldeki cevaplarla görüşmeyi bitir."

    # Cevap geldiğinde mesajı ve sayacı aynı checkpoint güncellemesine koy.
    payload = {
        "type": "question", "question": question, "options": options,
        "suggested": suggested, "why": why, "stage": stage, "number": number,
    }
    answer = str(interrupt(payload))
    answers = runtime.state.get("grilling_answers", [])
    return Command(update={
        "question_count": number,
        "grilling_answers": [*answers, {"question": question.strip(), "answer": answer}],
        "messages": [ToolMessage(
            name="ask_learner", tool_call_id=runtime.tool_call_id, content=answer, artifact=payload,
        )],
    })


@tool
def finish_grilling(brief: CourseBrief, runtime: ToolRuntime) -> str | ToolMessage:
    """TOC dayanağı doğrulanan brief'i çağırana iletir ve grilling'i bitirir.

    Doküman maddesi var olan bir URL'yi uydurma bir başlıkla eşleştiremez.
    Cevap geçmişini modelin özeti yerine gerçek kesintilerden al.

    Args:
        brief: Modelin gönderdiği yapılandırılmış özet.
        runtime: Görülen TOC maddelerini ve gerçek cevapları taşıyan bağlam.

    Returns:
        Doğrulanmış brief ile ok sonucu ya da düzeltme mesajı.
    """
    config = runtime.config.get("configurable", {})
    if runtime.state.get("question_count", 0) == 0 and config.get("path_id") is None:
        return "Bitirmeden önce gördüğün doküman başlıklarına dayanarak ask_learner ile bir kapsam sorusu sor."

    source_slug = config.get("source_slug")
    if source_slug is not None and brief.source_slug != source_slug:
        return "Kurs özeti için sunucunun seçtiği kaynağı kullan."

    # Kapsam satırının üç alanı da gerçekten dönmüş bir TOC kaydına ait olmalı.
    entries = {
        (item["section"], item["title"], item["url"]) for item in runtime.state.get("toc_entries", [])
        if item["source_slug"] == brief.source_slug
    }
    if any((item.section, item.title, item.url) not in entries for item in brief.scope_include):
        return "Kapsam maddelerinin bölüm, başlık ve URL değerleri get_toc çıktısıyla eşleşmeli."

    # Gerçek yanıtları brief şemasıyla yeniden doğrula ve sonucu modele kopyalama.
    data = brief.model_dump(mode="json")
    data["answers"] = runtime.state.get("grilling_answers", [])
    try:
        validated = CourseBrief.model_validate(data)
    except ValidationError:
        return "Kurs özeti kaydedilen cevaplarla doğrulanamadı."
    return ToolMessage(
        name="finish_grilling", tool_call_id=runtime.tool_call_id, content="ok",
        artifact=validated.model_dump(mode="json"),
    )


finish_grilling.handle_validation_error = explain_errors("Kurs özetini geçerli alanlarla yeniden gönder.")


def finished_brief(messages: list) -> CourseBrief | None:
    """Başarılı bir finish_grilling tool çağrısındaki doğrulanmış brief'i döndürür."""
    for message in reversed(messages):
        if isinstance(message, ToolMessage) and message.name == "finish_grilling" and message.artifact is not None:
            return CourseBrief.model_validate(message.artifact)
    return None

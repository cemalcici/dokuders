"""Alıştırma cevabını yalnız rubrik ve ilgili doküman parçalarıyla değerlendirir."""

from pathlib import Path
from xml.sax.saxutils import escape

from langchain.agents import create_agent
from langchain.agents.structured_output import (
    ProviderStrategy,
    StructuredOutputValidationError,
)
from langchain_core.messages import HumanMessage
from psycopg.rows import tuple_row
from pydantic import ValidationError

from dokuders.agents.course.design import load_skill_prompt
from dokuders.lessons.schemas import ExerciseBlock, ExerciseFeedback, rubric_lines

_SKILL = Path(__file__).parent / "degerlendirme" / "SKILL.md"
_ALL_PARTS = "Alıştırma metninde ayrı ayrı istenen her parça cevapta yer alır."


def _criteria(exercise: ExerciseBlock) -> list[str]:
    """Kayıtlı rubriğe teslimlerin tamamını denetleyen sabit son ölçütü ekler."""
    return [*rubric_lines(exercise.rubric), _ALL_PARTS]


def exercise_sources(conn, collection: str, exercise: ExerciseBlock) -> list[str]:
    """Yalnız alıştırmanın URL ve başlık çiftlerine ait parçaları koleksiyondan okur."""
    pairs = {(source.url, source.heading) for source in exercise.sources}
    urls, headings = zip(*sorted(pairs), strict=True)
    with conn.cursor(row_factory=tuple_row) as cursor:
        rows = cursor.execute(
            """
            SELECT refs.url, refs.heading, e.document
            FROM langchain_pg_embedding e
            JOIN langchain_pg_collection c ON c.uuid = e.collection_id
            JOIN unnest(%s::text[], %s::text[]) AS refs(url, heading)
              ON refs.url = e.cmetadata->>'url' AND refs.heading = e.cmetadata->>'heading'
            WHERE c.name = %s
            ORDER BY refs.url, refs.heading, (e.cmetadata->>'chunk_index')::int, e.id
            """,
            (list(urls), list(headings), collection),
        ).fetchall()
    if {(url, heading) for url, heading, _ in rows} != pairs:
        raise ValueError("Alıştırmanın kaynak parçaları eksik.")
    return [text for _, _, text in rows]


def evaluation_message(exercise: ExerciseBlock, sources: list[str], answer: str) -> HumanMessage:
    """Dört veri alanını etiketler ve metnin etiketleri kapatmasını engeller."""
    data = {
        "alistirma": exercise.prompt,
        "rubrik": "\n".join(f"{i}: {line}" for i, line in enumerate(_criteria(exercise))),
        "kaynaklar": "\n\n".join(sources)[:12_000],
        "ogrenci_cevabi": answer[:4000],
    }
    return HumanMessage(content="\n".join(f"<{tag}>{escape(value)}</{tag}>" for tag, value in data.items()))


def _validate(result: ExerciseFeedback, count: int) -> None:
    """İndekslerin rubriği tek kez kapsadığını ve kararla uyuştuğunu doğrular."""
    if not count or sorted(result.met + result.missing) != list(range(count)):
        raise ValueError("Karşılanan ve eksik ölçütler rubriği tam olarak bölmeli.")
    expected = "incorrect" if not result.met else "partial" if result.missing else "correct"
    if result.verdict != expected:
        raise ValueError("Değerlendirme kararı ölçütlerle uyuşmuyor.")


def assess(model, exercise: ExerciseBlock, sources: list[str], answer: str) -> ExerciseFeedback:
    """Sağlayıcının JSON Schema çıktısını doğrular ve geçersiz sonucu bir kez yeniden ister."""
    graph = create_agent(
        model=model, tools=[], system_prompt=load_skill_prompt(_SKILL),
        # ProviderStrategy, OpenRouter'a response_format.type=json_schema gönderir.
        response_format=ProviderStrategy(ExerciseFeedback),
    )
    message = evaluation_message(exercise, sources, answer)
    count = len(_criteria(exercise))
    for attempt in range(2):
        try:
            response = graph.invoke({"messages": [message]})
            result = ExerciseFeedback.model_validate(response.get("structured_response"))
            _validate(result, count)
        except (StructuredOutputValidationError, ValidationError, ValueError):
            if attempt:
                raise
        else:
            return result

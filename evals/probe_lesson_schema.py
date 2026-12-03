"""F06 canlı denemesi: Sonnet 5.5 gerçek sayfadan LessonContent ve Curriculum üretebiliyor mu.

Şemalar F08 ve F09'da LLM'in yapısal çıktı hedefi. Sağlayıcının JSON şema desteği sınırlı olduğu
için şemayı ajanlar yazılmadan önce gerçek modelle deniyoruz. Anahtar yalnız api konteynerinde:
    docker compose exec web python /app/evals/probe_lesson_schema.py
"""
import json
import time

from langchain.chat_models import init_chat_model

from dokuders.lessons.schemas import Curriculum, LessonContent, public_view
from dokuders.rag.ingest import fetch_page_via_mcp

url = "https://spark.apache.org/docs/latest/api/python/getting_started/testing_pyspark.html"
import asyncio

page = asyncio.run(fetch_page_via_mcp(url))
text = page["text"] if isinstance(page, dict) else page
llm = init_chat_model("openrouter:anthropic/claude-sonnet-5.5", temperature=0)
for model, ask in [(LessonContent, "Bu sayfadan Türkçe kısa bir ders yaz: bir anlatım, bir quiz, bir kod bloğu, bir alıştırma. Her blokta kaynak olarak sayfa url'si ve başlık ver."),
                   (Curriculum, "Bu sayfaya dayanarak 'PySpark ile unit test' için 2 modüllük bir müfredat ve 3 terimlik sözlük çıkar.")]:
    t = time.time()
    out = llm.with_structured_output(model, method="json_schema").invoke(f"{ask}\nURL: {url}\n\n{text[:20000]}")
    print(model.__name__, "OK", round(time.time() - t, 1), "s")
    if model is LessonContent:
        print([b.type for b in out.blocks])
        print(json.dumps(public_view(out), ensure_ascii=False)[:600])
    else:
        print([(m.title, len(m.lessons)) for m in out.modules], [g.term for g in out.glossary])

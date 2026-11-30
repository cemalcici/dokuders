"""Markdown chunking sırasında başlıkların, kaynakların ve kod örneklerinin korunduğunu sınar."""

import re
from pathlib import Path

from dokuders.rag.chunking import chunk_markdown


def test_chunk_markdown_keeps_page_metadata_and_headings():
    """Chunk'ların sayfa metadata'sını, başlıkları ve sıralarını koruduğunu doğrular.

    F03'te her arama sonucu özgün sayfaya ve bölüme bağlanabilmelidir.
    Küçük dbt örneği, boyut hedefi içinde birden fazla başlık sağlar.
    """
    text = (Path(__file__).parent / "fixtures" / "dbt_unit_tests_sample.md").read_text(encoding="utf-8")
    url = "https://docs.getdbt.com/docs/build/unit-tests.md"

    chunks = chunk_markdown(text, url, "dbt")

    # Her parçadan sayfaya dönülebilsin ve belge sırası yeniden kurulabilsin.
    assert chunks
    for index, chunk in enumerate(chunks):
        assert chunk.metadata["url"] == url
        assert chunk.metadata["source"] == "dbt"
        assert "heading" in chunk.metadata
        assert chunk.metadata["chunk_index"] == index
        assert len(chunk.page_content) <= 1500
    # Başlığın hem metinde hem kaynak metadata'sında görünmesini denetle.
    prerequisites = next(chunk for chunk in chunks if "## Prerequisites" in chunk.page_content)
    assert "Prerequisites" in prerequisites.metadata["heading"]


def test_chunk_markdown_splits_long_sections_without_losing_header_path():
    """Uzun bölüm boyut sınırına göre bölünürken başlık yolunun korunduğunu doğrular.

    F03'te karakter sınırı yüzünden bir bölüm birden fazla chunk'a ayrılabilir.
    Yapay uzun metin, bütün parçaların aynı başlık yolunu almasını sınar.
    """
    # Tek uzun paragraf, karakter splitter'ını kullanmaya zorlar.
    text = "# Unit tests\n\n## Prerequisites\n\n" + "Set up a dbt project. " * 150

    chunks = chunk_markdown(text, "https://example.com/dbt", "dbt")

    assert len(chunks) > 1
    assert all(len(chunk.page_content) <= 1500 for chunk in chunks)
    assert all(chunk.metadata["heading"] == "Unit tests > Prerequisites" for chunk in chunks)


def test_chunk_markdown_keeps_full_dbt_fixture_code_blocks_whole():
    """Tam dbt örneğindeki kod bloklarının içerik ve sıra bakımından korunduğunu doğrular.

    F03'te bulunan gerçek regresyonu yeniden yakalamak için üretim splitter'ından
    bağımsız olarak özgün örnekleri çıkarır ve chunk dizisiyle karşılaştırır.
    """
    text = (Path(__file__).parent / "fixtures" / "dbt_unit_tests_full.md").read_text(encoding="utf-8")
    fences = re.compile(r"^```.*$", re.MULTILINE)
    code_blocks = re.compile(r"^```\w+\n.*?^```$", re.MULTILINE | re.DOTALL)
    # Beklenen kodu chunker'dan bağımsız olarak doğrudan fixture'dan al.
    expected_blocks = code_blocks.findall(text)
    interior_lines = {line for block in expected_blocks for line in block.splitlines()[1:-1]}
    chunks = chunk_markdown(text, "https://example.com/dbt", "dbt")
    contents = [chunk.page_content for chunk in chunks]

    assert expected_blocks
    assert [chunk.metadata["chunk_index"] for chunk in chunks] == list(range(len(chunks)))
    # Tek kalan fence veya kod ortasından başlayan bir chunk, kesilmiş örneği gösterir.
    for content in contents:
        assert len(fences.findall(content)) % 2 == 0
        assert content.splitlines()[0] not in interior_lines
        assert len(content) <= 1500 or content in expected_blocks
    assert code_blocks.findall("\n\n".join(contents)) == expected_blocks


def test_chunk_markdown_keeps_oversized_code_with_a_longer_outer_fence():
    """Uzun dış fence ile çevrili, boyut sınırını aşan kod bloğunun bütün kaldığını doğrular.

    F03 paketleyicisi, örnek içindeki kısa fence'i ve başlık benzeri satırı
    belge yapısı saymamalıdır. Büyük kod bloğu ayrı bir chunk olarak kalır.
    """
    # Kısa iç fence ve daha uzun kapanış, gerçek dış bloğun sınırlarını sınar.
    code = "````markdown\n```\n# Inside the code\n" + "\t  code  \n" * 160 + "`````"
    text = f"#### Example\n\n{code}\n\nDone."

    chunks = chunk_markdown(text, "https://example.com/dbt", "dbt")

    assert [chunk.page_content for chunk in chunks] == ["#### Example", code, "Done."]
    assert all(chunk.metadata["heading"] == "Example" for chunk in chunks)


def test_chunk_markdown_overlaps_the_last_short_paragraph():
    """Son kısa paragrafın overlap olarak taşındığını ve kod bloğunun taşınmadığını doğrular.

    F03 paketleyicisi sınırın iki yanında kısa bağlamı korurken
    aynı kod örneğini komşu chunk'lara çoğaltmamalıdır.
    """
    # Uzun dış paragraflar, önce metnin taşındığı sonra kodun taşınmadığı iki sınır kurar.
    intro = "a" * 1350
    overlap = "Configure the model."
    code = "```yaml\n" + "  - name: example\n" * 10 + "```"
    outro = "b" * 1320
    text = f"{intro}\n\n{overlap}\n{code}\n{outro}"

    chunks = chunk_markdown(text, "https://example.com/dbt", "dbt")

    assert [chunk.page_content for chunk in chunks] == [
        f"{intro}\n\n{overlap}",
        f"{overlap}\n\n{code}",
        outro,
    ]

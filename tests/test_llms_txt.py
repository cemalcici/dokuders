"""llms.txt adapter'ının bölüm yollarını ve kullanılabilir belge URL'lerini sınar."""

from pathlib import Path

from dokuders.mcp_server import llms_txt


def test_parse_dbt_fixture():
    """dbt kayıtlarının ve bölüm yollarının çıkarıldığını, özetin 200 karakterle sınırlandığını doğrular.

    F02'nin get_toc filtresi iç içe bölüm yollarına dayanır. Gerçek dbt örneği
    hem kök bağlantıyı hem derin bir bölümü ve uzun özeti içerir.
    """
    text = (Path(__file__).parent / "fixtures/dbt_llms_sample.txt").read_text(encoding="utf-8")
    toc = llms_txt.parse_llms_txt(text, "https://docs.getdbt.com/llms.txt")

    # Site başlığını ve bölüm başlıklarından önce gelen kök kaydı ayrı ayrı denetle.
    assert toc["title"] == "dbt Developer Hub"
    assert len(toc["entries"]) == 16
    assert toc["entries"][0]["section"] == ""
    # Alt bölüm filtresinin kullanacağı yolu ve bağlam bütçesi için özet sınırını denetle.
    connection = next(entry for entry in toc["entries"] if entry["title"] == "Connect AlloyDB to dbt v1")
    assert connection["section"] == "Set up dbt > dbt local installation > Connect data platform"
    assert len(toc["entries"][1]["summary"]) == 200


def test_resolve_relative_url_without_summary():
    """Göreli URL'nin çözüldüğünü ve eksik özetin boş metin olarak döndüğünü doğrular.

    F02'de özet alanı isteğe bağlıdır. get_toc, özet bulunmadığında da
    başlığa göre arama yapabilmek için sabit bir kayıt yapısı kullanır.
    """
    # Küçük örnek, bölüm başlığı ve özet olmadan da bir sayfanın keşfedilebildiğini gösterir.
    toc = llms_txt.parse_llms_txt("# Docs\n- [Start](start.md)", "https://example.com/docs/llms.txt")

    assert toc["entries"] == [
        {"section": "", "title": "Start", "url": "https://example.com/docs/start.md", "summary": ""}
    ]


def test_resolve_relative_url_with_unencoded_spaces():
    """Göreli bağlantıdaki boşlukların %20 olarak kodlandığını doğrular.

    F02'de dizin kaydı sonraki fetch_page çağrısına adres sağlar.
    Dizin adında boşluk olsa da sonuç kullanılabilir bir URL olmalıdır.
    """
    # Alt dizin yolunun korunmasını ve boşluğun URL için kodlanmasını birlikte denetle.
    toc = llms_txt.parse_llms_txt(
        "- [Upgrade](Older versions/upgrading-to-v1.0.md)", "https://example.com/docs/llms.txt"
    )

    assert [entry["url"] for entry in toc["entries"]] == [
        "https://example.com/docs/Older%20versions/upgrading-to-v1.0.md"
    ]


def test_parse_title_with_brackets():
    """Bağlantı başlığındaki köşeli parantezlerin korunduğunu doğrular.

    F02 parser'ı, başlık metnindeki köşeli parantezi Markdown bağlantısının
    bittiği yer sanmamalıdır. Böylece aranan hata etiketi başlıkta kalır.
    """
    # Kayıt karşılaştırması, iç parantezlerin adres veya özet alanını kaydırmadığını gösterir.
    toc = llms_txt.parse_llms_txt(
        "- [[Error] Could not find my_project package](error.md): Troubleshooting",
        "https://example.com/llms.txt",
    )

    assert toc["entries"] == [
        {
            "section": "",
            "title": "[Error] Could not find my_project package",
            "url": "https://example.com/error.md",
            "summary": "Troubleshooting",
        }
    ]

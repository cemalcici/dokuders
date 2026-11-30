"""Gerçek dokümanlarla adapter çıktılarını ve chunking uyumunu sınar."""

import re
import zlib
from pathlib import Path

import pytest

from dokuders.mcp_server import html_links, html_to_md, sphinx_inv
from dokuders.rag.chunking import chunk_markdown

FIXTURES = Path(__file__).parent / "fixtures"
AIRFLOW = "https://airflow.apache.org/docs/apache-airflow/stable/"
SPARK = "https://spark.apache.org/docs/latest/"
PYSPARK_PAGE = f"{SPARK}api/python/getting_started/testing_pyspark.html"
FENCE = r"^\s*```"


def test_airflow_inventory():
    """Sphinx envanterinden yalnız belge sayfalarının ve kısa bölüm yollarının geldiğini doğrular."""
    toc = sphinx_inv.parse_objects_inv((FIXTURES / "airflow_objects.inv").read_bytes(), AIRFLOW)

    assert toc["title"] == "apache-airflow 3.4.0"
    assert len(toc["entries"]) == 240
    assert all(entry["url"].startswith(AIRFLOW) for entry in toc["entries"])
    assert all(entry["section"].count(" > ") <= 1 for entry in toc["entries"])
    assert {
        "section": "_api > airflow",
        "title": "airflow.example_dags.example_asset_alias",
        "url": f"{AIRFLOW}_api/airflow/example_dags/example_asset_alias/index.html",
        "summary": "",
    } in toc["entries"]


def test_pyspark_inventory():
    """PySpark envanterinin tüm belge sayfalarını içerdiğini doğrular."""
    toc = sphinx_inv.parse_objects_inv(
        (FIXTURES / "pyspark_objects.inv").read_bytes(), f"{SPARK}api/python/"
    )

    assert len(toc["entries"]) == 2578
    assert {
        "section": "getting_started",
        "title": "Testing PySpark",
        "url": PYSPARK_PAGE,
        "summary": "",
    } in toc["entries"]


def test_inventory_rejects_large_decompressed_body():
    """Sıkıştırılmış envanterin açıldığında boyut sınırını aşmasını engeller."""
    header = (FIXTURES / "pyspark_objects.inv").read_bytes().split(b"\n", 4)[:4]
    data = b"\n".join(header) + b"\n" + zlib.compress(b"x" * (32 * 1024 * 1024 + 1))

    with pytest.raises(ValueError, match="exceeds .* after decompression"):
        sphinx_inv.parse_objects_inv(data, SPARK)


def test_inventory_shorthand():
    """Sphinx'in kısalttığı URL ve başlığın sayfa adıyla tamamlandığını doğrular."""
    header = (
        b"# Sphinx inventory version 2\n# Project: PySpark\n# Version: 4\n"
        b"# The remainder of this file is compressed using zlib.\n"
    )
    data = header + zlib.compress(
        b"getting_started/testing_pyspark std:doc -1 pages/$ -\n"
        b"pyspark.sql py:module 0 reference.html#module-pyspark.sql -\n"
        b"pyspark.sql std:label -1 index.html#docs std:doc 0 fake.html Fake\n"
    )

    assert sphinx_inv.parse_objects_inv(data, SPARK) == {
        "title": "PySpark 4",
        "entries": [{
            "section": "getting_started",
            "title": "getting_started/testing_pyspark",
            "url": f"{SPARK}pages/getting_started/testing_pyspark",
            "summary": "",
        }],
    }


def test_pyspark_markdown_keeps_code_blocks():
    """PySpark sayfasının örneklerini chunking boyunca bütün tutar."""
    html = (FIXTURES / "pyspark_testing_pyspark.html").read_text(encoding="utf-8")
    markdown = html_to_md.html_to_markdown(html, PYSPARK_PAGE)

    assert "# Testing PySpark" in markdown.splitlines()
    assert "```python" in markdown.splitlines()
    assert not re.search(r"^\[\d+\]:$", markdown, re.MULTILINE)
    assert len(re.findall(FENCE, markdown, re.MULTILINE)) == 32
    assert "¶" not in markdown
    assert "Quickstart: DataFrame" not in markdown
    assert f"[here]({SPARK}api/python/reference/pyspark.testing.html)" in markdown
    chunks = chunk_markdown(markdown, PYSPARK_PAGE, "pyspark")
    fence_counts = [len(re.findall(FENCE, chunk.page_content, re.MULTILINE)) for chunk in chunks]
    assert all(count % 2 == 0 for count in fence_counts)
    assert sum(fence_counts) == 32


def test_airflow_markdown_rewrites_relative_links():
    """Airflow ana içeriğinin göreli bağlantılarını kaynak olarak kullanılabilir tutar."""
    html = (FIXTURES / "airflow_index.html").read_text(encoding="utf-8")
    markdown = html_to_md.html_to_markdown(html, f"{AIRFLOW}index.html")

    assert "# What is Airflow®?" in markdown.splitlines()
    assert markdown.lstrip().startswith("# ")
    assert "Navigate" not in markdown
    assert "[Home](" not in markdown
    assert "```python" in markdown.splitlines()
    assert f"]({AIRFLOW}core-concepts/tasks.html)" in markdown
    assert "Source Code" not in markdown
    assert "<script" not in markdown
    assert "¶" not in markdown


def test_spark_html_links():
    """Spark menü sırasının ilk başlığı koruduğunu ve belge URL'lerini sınırladığını doğrular."""
    html = (FIXTURES / "spark_index.html").read_text(encoding="utf-8")
    toc = html_links.parse_html_links(html, SPARK)
    urls = [entry["url"] for entry in toc["entries"]]

    assert {
        "section": "Programming Guides",
        "title": "SQL, DataFrames, and Datasets",
        "url": f"{SPARK}sql-programming-guide.html",
        "summary": "",
    } in toc["entries"]
    assert all(url.startswith(SPARK) and url.endswith(".html") for url in urls)
    assert len(urls) == len(set(urls))

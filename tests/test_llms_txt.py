from pathlib import Path

from dokuders.mcp_server import llms_txt


def test_parse_dbt_fixture():
    text = (Path(__file__).parent / "fixtures/dbt_llms_sample.txt").read_text(encoding="utf-8")
    toc = llms_txt.parse_llms_txt(text, "https://docs.getdbt.com/llms.txt")

    assert toc["title"] == "dbt Developer Hub"
    assert len(toc["entries"]) == 16
    assert toc["entries"][0]["section"] == ""
    connection = next(entry for entry in toc["entries"] if entry["title"] == "Connect AlloyDB to dbt v1")
    assert connection["section"] == "Set up dbt > dbt local installation > Connect data platform"
    assert len(toc["entries"][1]["summary"]) == 200


def test_resolve_relative_url_without_summary():
    toc = llms_txt.parse_llms_txt("# Docs\n- [Start](start.md)", "https://example.com/docs/llms.txt")

    assert toc["entries"] == [
        {"section": "", "title": "Start", "url": "https://example.com/docs/start.md", "summary": ""}
    ]


def test_resolve_relative_url_with_unencoded_spaces():
    toc = llms_txt.parse_llms_txt(
        "- [Upgrade](Older versions/upgrading-to-v1.0.md)", "https://example.com/docs/llms.txt"
    )

    assert [entry["url"] for entry in toc["entries"]] == [
        "https://example.com/docs/Older%20versions/upgrading-to-v1.0.md"
    ]


def test_parse_title_with_brackets():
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

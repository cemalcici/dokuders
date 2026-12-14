# Documentation sources

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/usage/sources/)

A course is always built from one registered documentation source. The course agent can only browse sources that are in the `sources` table; any other URL is rejected.

## Registered sources

These rows are created (or updated by `slug`) every time the API starts, from `src/dokuders/db/schema.sql`:

| `slug` | Name | `docs_url` | `toc_format` |
| --- | --- | --- | --- |
| `dbt` | dbt | `https://docs.getdbt.com` | `llms_txt` |
| `spark` | Apache Spark | `https://spark.apache.org/docs/latest/` | `html` |
| `pyspark` | PySpark | `https://spark.apache.org/docs/latest/api/python/` | `sphinx` |
| `airflow` | Apache Airflow | `https://airflow.apache.org/docs/apache-airflow/stable/` | `sphinx` |
| `dokuders` | dokuders | `https://dokuders.cemalcici.com/latest/tr/llms.txt` | `llms_txt` |
| `github-actions` | GitHub Actions | `https://docs.github.com/en/actions/` | `html` |
| `kafka` | Apache Kafka | `https://kafka.apache.org/44/` | `html` |
| `langchain` | LangChain | `https://docs.langchain.com/oss/python/langchain` | `llms_txt` |
| `langgraph` | LangGraph | `https://docs.langchain.com/oss/python/langgraph` | `llms_txt` |
| `deepagents` | Deep Agents | `https://docs.langchain.com/oss/python/deepagents` | `llms_txt` |
| `fastapi` | FastAPI | `https://fastapi.tiangolo.com/` | `html` |
| `fastmcp` | FastMCP | `https://gofastmcp.com` | `llms_txt` |
| `jinja` | Jinja | `https://jinja.palletsprojects.com/en/stable/` | `sphinx` |

PySpark is a separate source because its guides live on a separate Sphinx site; the main Spark site does not link to them. LangChain, LangGraph and Deep Agents share one site; each source covers only its own path. The Kafka address is tied to version 4.4 and has to be updated for a new release.

## How the table of contents is found

The MCP tool `get_toc` (in `src/dokuders/mcp_server/server.py`) tries three adapters in this order and uses the first that works:

1. **`llms_txt`**: `/llms.txt` at the root of the `docs_url` host, or `docs_url` itself if it ends in `llms.txt`. Best coverage. If the root file is used and `docs_url` has a path, only pages under that path are kept; if the root file lists other `.txt` indexes instead of pages, those are searched one level deep. If nothing matches, all entries are kept.
2. **`sphinx`**: `objects.inv` in the `docs_url` directory (Sphinx's published inventory), if it lists pages.
3. **`html`**: the links on the `docs_url` page and, one level deeper, on the first 60 pages it links to. Deeper pages are not found. Addresses without an extension count as pages only if the `docs_url` page has no `.html` links.

The `toc_format` column records which adapter applies; it must be one of `llms_txt`, `sphinx`, `html`. Page bodies are fetched with `fetch_page`: HTML main content is converted to Markdown, while Markdown (without its leading YAML front matter) and plain text are used as they are. All fetches go through the MCP server's SSRF checks, so `docs_url` must be a public `http`/`https` address on port 80 or 443.

## Add a source

### 1. Check which adapter the site gets

With the stack running:

```sh
docker compose exec web python -c "
import asyncio
from dokuders.rag.ingest import call_mcp_tool
toc = asyncio.run(call_mcp_tool('get_toc', url='https://docs.example.com/'))
print(toc['format'], toc['total_entries'])
print([s['section'] for s in toc['sections']][:20])
"
```

Use the printed format as `toc_format`. If you get `html` with only a handful of entries, try a page with a fuller navigation (for example the docs index) as `docs_url`.

### 2. Insert the row

```sh
docker compose exec postgres psql -U postgres -d dokuders -c \
  "INSERT INTO sources (slug, name, docs_url, toc_format)
   VALUES ('mytool', 'My Tool', 'https://docs.example.com/', 'sphinx');"
```

`slug` must be unique. No restart is needed: the agent reads the table on every run, and the new source appears in **Doküman kaynağı** when the new-course page is reloaded. Rows you insert yourself are kept across restarts; the startup upsert only touches the slugs in the table above.

### 3. Contribute it (optional)

To ship a source with dokuders, add it to the `INSERT INTO sources` statement in `src/dokuders/db/schema.sql` and open a pull request. Mention which adapter it uses and a course you created with it.

## Known limits

- Links to the `.md` pages of dbt, LangChain, LangGraph, Deep Agents and FastMCP are shown as their HTML pages in the UI. This mapping is hard-coded for `docs.getdbt.com`, `docs.langchain.com` and `gofastmcp.com` (`src/dokuders/web/curriculum.py`); other `llms.txt` sources that list `.md` URLs show them as they are.
- `html` sources cover only the links described above. If a site offers neither `llms.txt` nor `objects.inv`, choose the most complete navigation page as `docs_url`.
- Embeddings and search quality were measured on dbt, PySpark and Airflow pages with Turkish questions. Other sites may behave differently.

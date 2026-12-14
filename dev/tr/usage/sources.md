# Doküman kaynakları

🇬🇧 [English](https://dokuders.cemalcici.com/latest/usage/sources/)

Bir kurs her zaman kayıtlı tek bir doküman kaynağından kurulur. Kurs ajanı yalnız `sources` tablosundaki kaynaklarda gezinebilir; başka bir URL reddedilir.

## Kayıtlı kaynaklar

Bu satırlar API her açıldığında `src/dokuders/db/schema.sql`'den oluşturulur (ya da `slug`'a göre güncellenir):

| `slug` | Ad | `docs_url` | `toc_format` |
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

PySpark ayrı bir kaynaktır, çünkü rehberleri ayrı bir Sphinx sitesindedir; ana Spark sitesi onlara bağlantı vermez. LangChain, LangGraph ve Deep Agents aynı siteyi paylaşır; her kaynak yalnız kendi yolunu kapsar. Kafka adresi 4.4 sürümüne bağlıdır ve yeni sürümde güncellenmelidir.

## İçindekiler nasıl bulunur

MCP aracı `get_toc` (`src/dokuders/mcp_server/server.py`) üç adapter'ı bu sırayla dener ve ilk çalışanı kullanır:

1. **`llms_txt`**: `docs_url` host'unun kökündeki `/llms.txt`, ya da `llms.txt` ile bitiyorsa `docs_url`'nin kendisi. En geniş kapsam. Kökteki dosya kullanılıyorsa ve `docs_url` bir yol içeriyorsa yalnız o yolun altındaki sayfalar kalır; kökteki dosya sayfa yerine başka `.txt` dizinlerini listeliyorsa bunlar bir düzey aranır. Hiçbir şey eşleşmezse bütün kayıtlar kalır.
2. **`sphinx`**: `docs_url` dizinindeki `objects.inv` (Sphinx'in yayımladığı envanter), sayfa listeliyorsa.
3. **`html`**: `docs_url` sayfasındaki bağlantılar ve bir düzey derinde, onun bağlantı verdiği ilk 60 sayfadaki bağlantılar. Daha derindeki sayfalar bulunmaz. Uzantısız adresler yalnız `docs_url` sayfasında hiç `.html` bağlantısı yoksa sayfa sayılır.

`toc_format` sütunu hangi adapter'ın geçerli olduğunu kaydeder; `llms_txt`, `sphinx` ya da `html` olmalıdır. Sayfa gövdeleri `fetch_page` ile indirilir: HTML ana içeriği Markdown'a çevrilir, Markdown (baştaki YAML ön bilgisi atılarak) ve düz metin olduğu gibi kullanılır. Bütün indirmeler MCP sunucusunun SSRF denetimlerinden geçer; bu yüzden `docs_url` 80 ya da 443 portunda, herkese açık bir `http`/`https` adresi olmalıdır.

## Kaynak ekleme

### 1. Sitenin hangi adapter'ı aldığını kontrol et

Yığın çalışırken:

```sh
docker compose exec web python -c "
import asyncio
from dokuders.rag.ingest import call_mcp_tool
toc = asyncio.run(call_mcp_tool('get_toc', url='https://docs.example.com/'))
print(toc['format'], toc['total_entries'])
print([s['section'] for s in toc['sections']][:20])
"
```

Yazdırılan biçimi `toc_format` olarak kullan. `html` ve yalnız birkaç kayıt görürsen `docs_url` olarak gezinmesi daha dolu bir sayfayı (ör. belge ana sayfası) dene.

### 2. Satırı ekle

```sh
docker compose exec postgres psql -U postgres -d dokuders -c \
  "INSERT INTO sources (slug, name, docs_url, toc_format)
   VALUES ('mytool', 'My Tool', 'https://docs.example.com/', 'sphinx');"
```

`slug` benzersiz olmalı. Yeniden başlatma gerekmez: ajan tabloyu her çalışmada okur ve yeni kaynak, yeni kurs sayfası yenilenince **Doküman kaynağı** listesinde görünür. Kendi eklediğin satırlar yeniden başlatmalarda korunur; açılıştaki upsert yalnız yukarıdaki tablodaki slug'lara dokunur.

### 3. Katkı olarak gönder (isteğe bağlı)

Bir kaynağı dokuders'le birlikte dağıtmak için onu `src/dokuders/db/schema.sql` içindeki `INSERT INTO sources` ifadesine ekle ve pull request aç. Hangi adapter'ı kullandığını ve onunla oluşturduğun bir kursu belirt.

## Bilinen sınırlar

- dbt, LangChain, LangGraph, Deep Agents ve FastMCP'nin `.md` sayfalarına giden bağlantılar arayüzde HTML sayfaları olarak gösterilir. Bu eşleme `docs.getdbt.com`, `docs.langchain.com` ve `gofastmcp.com` için koda gömülüdür (`src/dokuders/web/curriculum.py`); `.md` URL'leri listeleyen diğer `llms.txt` kaynaklarında bağlantılar olduğu gibi görünür.
- `html` kaynakları yalnız yukarıda anlatılan bağlantıları kapsar. Site ne `llms.txt` ne `objects.inv` sunuyorsa `docs_url` olarak en dolu gezinme sayfasını seç.
- Embedding ve arama kalitesi dbt, PySpark ve Airflow sayfalarında Türkçe sorularla ölçüldü. Başka sitelerde sonuçlar farklı olabilir.

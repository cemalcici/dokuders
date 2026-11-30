"""llms.txt içeriğini MCP get_toc tool'unun filtreleyebileceği kayıtlara dönüştürür."""

import re
from urllib.parse import urljoin

# F02 ayrıştırıcısı site başlığı ve üç bölüm derinliğiyle bir arama yolu kurar.
HEADING = re.compile(r"(#{1,4})\s+(.+)")
# Yalnız dizin öğelerini al ve iki noktadan sonraki isteğe bağlı özeti ayrı yakala.
LINK = re.compile(r"-\s+\[(.+?)\]\((.+?)\)(?::\s*(.*))?")


def parse_llms_txt(text: str, base_url: str) -> dict:
    """Belge başlığını ve bölüm yollarıyla etiketlenmiş bağlantıları çıkarır.

    F02'de get_toc filtresinin bölüm ve alt bölümleri seçebilmesi için
    başlıklar yol olarak saklanır. Göreli bağlantıları base_url üzerinden
    çözer ve özetleri 200 karakterde keser.

    Args:
        text: llms.txt dosyasının metni.
        base_url: Göreli belge bağlantılarının çözüleceği llms.txt adresi.

    Returns:
        Site başlığı ve bölüm, başlık, URL, özet alanlarını içeren kayıtlar.

    Raises:
        ValueError: Taban adresi veya belge bağlantısı URL olarak ayrıştırılamazsa.
    """
    title = ""
    headings = []
    entries = []
    # Tam satır eşleşmesiyle serbest metni atla ve dizin yapısını sırayla oku.
    for line in text.splitlines():
        line = line.strip()
        if heading := HEADING.fullmatch(line):
            markers, name = heading.groups()
            level = len(markers)
            # Yeni site başlığı önceki bölüm yolunu geçersiz kılar.
            if level == 1:
                title = name
                headings.clear()
            else:
                # Kardeş veya üst bölüme geçerken yalnız hâlâ geçerli üst başlıkları tut.
                while headings and headings[-1][0] >= level:
                    headings.pop()
                headings.append((level, name))
        elif link := LINK.fullmatch(line):
            # Kaydı etkin bölüm yoluna bağla ve adresi sayfa indirmesine hazırla.
            name, url, summary = link.groups()
            entries.append({
                "section": " > ".join(name for _, name in headings),
                "title": name,
                "url": urljoin(base_url, url.replace(" ", "%20")),
                "summary": (summary or "")[:200],
            })

    return {"title": title, "entries": entries}

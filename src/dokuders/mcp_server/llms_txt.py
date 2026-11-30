import re
from urllib.parse import urljoin

HEADING = re.compile(r"(#{1,4})\s+(.+)")
LINK = re.compile(r"-\s+\[(.+?)\]\((.+?)\)(?::\s*(.*))?")


def parse_llms_txt(text: str, base_url: str) -> dict:
    title = ""
    headings = []
    entries = []
    for line in text.splitlines():
        line = line.strip()
        if heading := HEADING.fullmatch(line):
            markers, name = heading.groups()
            level = len(markers)
            if level == 1:
                title = name
                headings.clear()
            else:
                while headings and headings[-1][0] >= level:
                    headings.pop()
                headings.append((level, name))
        elif link := LINK.fullmatch(line):
            name, url, summary = link.groups()
            entries.append({
                "section": " > ".join(name for _, name in headings),
                "title": name,
                "url": urljoin(base_url, url.replace(" ", "%20")),
                "summary": (summary or "")[:200],
            })

    return {"title": title, "entries": entries}

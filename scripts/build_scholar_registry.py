"""Build honor records from public rosters. Reuse cached documents by default."""
import argparse
import json
import re
import unicodedata
from collections import Counter
from urllib.parse import urljoin

import pymupdf
import requests
from bs4 import BeautifulSoup
from pypinyin import lazy_pinyin
from registry_build import CACHE, OUT, save, date_of

SOURCES = {
    "aaai": "https://aaai.org/about-aaai/aaai-awards/the-aaai-fellows-program/elected-aaai-fellows/",
    "isca": "https://isca-speech.org/ISCA-Fellow-Program",
    "cas": "https://casad.cas.cn/ysxx2022/ysmd/qtys/",
    "cae": "https://www.cae.cn/cae/sites/main/nav_qtysmd.jsp?ColumnID=48",
    "ieee2": "https://signalprocessingsociety.org/community-involvement/ieee-member-elevation",
    "ieee26": "https://signalprocessingsociety.org/our-story/news-updates/2026/01/45-sps-members-elevated-fellows",
    "acm2024": "https://awards.acm.org/binaries/content/assets/awards/awards-booklet-2024.pdf",
    "acm3": "https://awards.acm.org/binaries/content/assets/awards/awards-booklet-2025.pdf",
    "acm2026": "https://awards.acm.org/binaries/content/assets/awards/awards-booklet-2026.pdf"
}
ACL = "https://www.aclweb.org/aclwiki/ACL_Fellows"


def clean(text):
    return " ".join(unicodedata.normalize("NFKC", text).split()).strip(" ,")


def record(name, honor, url, year=None, institution=None):
    return dict(name=clean(name), aliases=[], honor=honor, year=year,
                affiliation=clean(institution or "") or None, source_url=url)


def html_rows(key, data):
    soup = BeautifulSoup(data, "html.parser")
    url = SOURCES[key]
    if key in ("cas", "cae"):
        selector = 'a[href*="/ysmd/"][href$=".html"]' if key == "cas" else "li.name_list a"
        for a in soup.select(selector):
            name = clean(a.text).replace("(女)", "").replace(" ", "")
            profile = urljoin(url, a.get("href", "")).replace("http://casad.", "https://casad.")
            yield record(name, "中国科学院院士" if key == "cas" else "中国工程院院士",
                         profile if profile.startswith("https://") else url)
    elif key == "isca":
        for tr in soup.select("tr"):
            cells = [clean(td.text) for td in tr.find_all("td", recursive=False)]
            if len(cells) >= 6 and re.fullmatch(r"20\d\d", cells[5]):
                yield record(cells[1]+" "+cells[0], "ISCA Fellow", url, int(cells[5]))
    elif key == "aaai":
        for h in soup.select("h2"):
            m = re.search(r"Elected in (\d{4})", h.text)
            if not m:
                continue
            for para in h.find_next_siblings(["p", "h2"]):
                if para.name == "h2":
                    break
                for em in para.select("em"):
                    name = clean(str(em.previous_sibling or ""))
                    if name == "Christopher D. Manning, S" and em.text.startswith("tanford"):
                        name = "Christopher D. Manning"
                        em.string = "S" + em.text
                    if name and len(name) < 60 and not name.startswith("<"):
                        yield record(name, "AAAI Fellow", url, int(m[1]), em.text)
                if not para.em and para.text.startswith("Peter F. Patel-Schneider"):
                    yield record("Peter F. Patel-Schneider", "AAAI Fellow", url, int(m[1]))
    else:
        year = 2025 if key == "ieee2" else 2026
        if f"January {year}" not in clean(soup.get_text(" ")):
            raise ValueError("Unexpected IEEE class")
        for tag in soup.select("p strong" if year == 2025 else "li strong"):
            if re.match(r"^.{2,55}?,\s*for\b", clean(tag.parent.get_text(" ", strip=True)), re.I):
                yield record(tag.text, "IEEE Fellow", url, year)


def acm_rows(key, data):
    url = SOURCES[key]
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if key == "acm2024":
            for i in range(42, 53):
                lines = doc[i].get_text().splitlines()
                if "ACM Fellows" not in lines:
                    raise ValueError("Unexpected ACM roster")
                names = []
                for line in lines[2:-2]:
                    if line.startswith("*"):
                        continue
                    if line.startswith(" ") and names:
                        names[-1] += line.strip() if names[-1].endswith("-") else line
                    else:
                        names.append(line)
                for name in names:
                    yield record(name.rstrip(" *"), "ACM Fellow", url+f"#page={i+1}",
                                 2023 if "*" in name else None)
            yield record("Avi Wigderson", "Turing Award", url+"#page=5", 2023)
            text = doc[34].get_text().split("ACM Prize in Computing")[0]
            for year, name in re.findall(r"^(\d{4}) (.+)$", text, re.M):
                if year == "2014":
                    name = "Michael Stonebraker"
                yield record(name, "Turing Award", url+"#page=35", int(year))
            return

        year, page, winners = (
            (2024, 19, ["Andrew G. Barto", "Richard S. Sutton"]) if key == "acm3"
            else (2025, 18, ["Charles H. Bennett", "Gilles Brassard"])
        )
        for name in winners:
            yield record(name, "Turing Award", url+"#page=6", year)
        for line in doc[page].get_text().split("org/fellows.")[-1].splitlines():
            name, comma, _ = line.partition(",")
            if comma and len(name.split()) >= 2:
                yield record(name, "ACM Fellow", url+f"#page={page+1}", year)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    acl = OUT / "acl.tsv"
    rows = []
    for line in acl.read_text(encoding="utf8").splitlines():
        year, name, *aff = line.split("\t")
        rows.append(record(name, "ACL Fellow", ACL, int(year), "".join(aff)))
    sources = {"acl": dict(url=ACL, count=len(rows), date=date_of(acl), coverage="2011–2025 snapshot")}
    for key, url in SOURCES.items():
        path = CACHE / key
        parse = acm_rows if key.startswith("acm") else html_rows
        info = sources[key] = {"url": url}
        if args.refresh or not path.exists():
            try:
                response = requests.get(url, timeout=30)
                response.raise_for_status()
                new = list(parse(key, response.content))
                if path.exists() and len(new) < len(list(parse(key, path.read_bytes()))):
                    raise ValueError("Partial refresh")
                if not new or any(not r["name"] for r in new):
                    raise ValueError("Empty roster")
                path.write_bytes(response.content)
            except Exception as exc:
                info["error"] = type(exc).__name__
                if not path.exists():
                    raise RuntimeError(f"Missing {key} source. Existing registry left intact. {info}") from exc
                info["using_cache"] = True
        batch = list(parse(key, path.read_bytes()))
        unique = {(r["name"], r["source_url"], r["honor"], r["year"]): r for r in batch}
        info.update(count=len(unique), duplicates=len(batch)-len(unique), date=date_of(path))
        batch = list(unique.values())
        rows.extend(batch)
    # Optional supplemental records from official exports, in the same JSONL format.
    extra = OUT / "supplement.jsonl"
    if extra.exists():
        for line in extra.read_text(encoding="utf8").splitlines():
            row = json.loads(line)
            if not all(row.get(k) for k in ("name", "honor", "source_url")):
                raise ValueError("Missing source or identity in supplement")
            rows.append(row)
    for row in rows:
        if re.fullmatch(r"[一-鿿]{2,4}", row["name"]):
            surname, *given = lazy_pinyin(row["name"])
            row["pinyin_hint"] = "".join(given).title() + " " + surname.title()
    rows = list({(r["honor"], r["name"], r.get("year"), r["source_url"]): r for r in rows}.values())
    counts = Counter(r["honor"] for r in rows)
    print(counts)
    save("scholars", rows, sources=sources, counts=counts,
         coverage="IEEE SPS announcements only 2025–26. ACM roster through 2023 plus 2024–25. "
                  "Turing 1966–2025. CAS/CAE current lists. AAAI/ISCA published election lists. "
                  "Dates are local snapshot dates. Missing years and identities are unknown.")


if __name__ == "__main__":
    main()

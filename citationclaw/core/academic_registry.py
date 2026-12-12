"""In-memory lookup of venue metadata and candidate honors. No network access."""
from collections import defaultdict
import json
from pathlib import Path
import re
import unicodedata

DEFAULT = Path(__file__).resolve().parents[2] / "resources/registry"


def norm(text):
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


def person_keys(name):
    words = norm(name).split()
    if not words:
        return set()
    keys = {" ".join(words)}

    if "," in name:
        last, first = name.split(",", 1)
        keys = {norm(first + " " + last)}
    return keys


def bare(value):
    return (value or "").rstrip("/").split("/")[-1].casefold()


def track_for(name):
    key = norm(name)
    for track, pattern in [("findings", r"findings"), ("workshop", r"workshops?"),
                           ("demo", r"demos?|demonstrations?"), ("short", r"short papers?"),
                           ("full", r"(full|regular) papers?")]:
        if re.search(r"\b" + pattern + r"\b", key):
            return track
    return "unknown"


class AcademicRegistry:
    def __init__(self, directory=DEFAULT):
        self.people = defaultdict(list)
        self.venues = defaultdict(list)
        for kind, index in [("scholars", self.people), ("venues", self.venues)]:
            for line in (Path(directory) / f"{kind}.jsonl").read_text(encoding="utf8").splitlines():
                row = json.loads(line)
                names = [row["name"], *row.get("aliases", [])]
                if kind == "scholars":
                    keys = {("name", k) for n in names for k in person_keys(n)}
                    if row.get("pinyin_hint"):
                        keys.update(("pinyin", k) for k in person_keys(row["pinyin_hint"]))
                    # Only manually verified links belong in the optional ID fields.
                    for field in ("openalex_id", "s2_id", "orcid"):
                        if row.get(field):
                            keys.add((field, bare(row[field])))
                else:
                    keys = {("source_id", bare(i)) for i in row["openalex_source_ids"]}
                    keys.update(("name", norm(n)) for n in names + [row["abbreviation"]])
                    if row["issn_l"]:
                        keys.add(("issn", norm(row["issn_l"]).replace(" ", "")))
                for key in keys:
                    index[key].append(row)

    def match_author(self, author):
        ids = [(f, bare(author.get(f))) for f in ("openalex_id", "s2_id", "orcid") if author.get(f)]
        names = sorted(person_keys(author.get("name") or ""))
        keys = ids + [("name", k) for k in names]
        reversed_names = [" ".join(reversed(k.split())) for k in names if len(k.split()) == 2]
        keys.extend(("reversed", k) for k in reversed_names)
        keys.extend(("pinyin", k) for k in names + reversed_names)
        institutions = {norm(author.get("affiliation"))}
        institutions.update(norm(i.get("display_name")) for i in author.get("institutions") or [])
        matches = []
        seen = set()
        for key in keys:
            lookup = ("name", key[1]) if key[0] == "reversed" else key
            for row in self.people.get(lookup, []):
                if id(row) in seen:
                    continue
                seen.add(id(row))
                conflict = any(row.get(f) and bare(row[f]) != value for f, value in ids)
                status = "possible"
                if not conflict:
                    if key[0] in ("orcid", "openalex_id", "s2_id"):
                        status = "verified"
                    elif key[0] == "name" and row.get("affiliation") and norm(row["affiliation"]) in institutions:
                        status = "probable"
                matches.append({**row, "match_status": status, "match_method": key[0]})
        return matches

    def match_venue(self, work):
        raw = (work.get("primary_location") or {}).get("source") or {}
        name = work.get("venue") or raw.get("display_name") or ""
        kind = raw.get("type") or work.get("venue_type")
        track = track_for(name)
        result = dict(name=name, type=kind, track=track, ccf_rank=None,
                      ccf_applicability="unknown", match_method=None)
        if kind == "repository" or re.match(r"^arxiv\b", name, re.I):
            return dict(result, type="repository", ccf_applicability="excluded")
        keys = [("source_id", bare(raw.get("id") or work.get("openalex_source_id")))]
        issns = [raw.get("issn_l"), work.get("issn_l"), *(raw.get("issn") or [])]
        keys.extend(("issn", norm(i).replace(" ", "")) for i in issns if i)
        keys.append(("name", norm(name)))
        if track != "unknown":
            base = re.sub(r"\b(?:findings of|findings|workshops?|demos?|demonstrations?|(?:short|full|regular) papers?)\b", " ", norm(name))
            keys.append(("name", norm(base)))
        for method, value in keys:
            candidates = self.venues.get((method, value), [])
            if not candidates:
                continue
            if len({r["abbreviation"] for r in candidates}) > 1:
                break
            row = candidates[0]
            if track == "unknown":
                track = track_for(row["name"])
            # ASRU and SLT are listed venues whose official names contain Workshop.
            if track == "workshop" and row["abbreviation"] in {"ASRU", "SLT"} and norm(name) == norm(row["name"]):
                track = "unknown"
            result.update(name=row["abbreviation"], type=row["type"], match_method=method,
                          track=track, ccf_rank=row["ccf_rank"], source_url=row["source_url"],
                          ccf_edition=row["ccf_edition"])
            if row["ccf_rank"] and (row["type"] == "journal" or track == "full"):
                result["ccf_applicability"] = "applicable"
            break
        if track in {"findings", "workshop", "demo", "short"}:
            result["ccf_applicability"] = "excluded"
        return result

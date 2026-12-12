"""Compile the reviewed OpenAlex crosswalk and CCF seventh edition page references."""
from registry_build import OUT, save, date_of

PDF = "https://kyc.lsu.edu.cn/_upload/article/files/20/77/2cbaa3754eb9aff9ed74cafed8ff/23a8de02-594c-445f-b084-69b0193c05b3.pdf"
# Physical PDF pages. No inferred rank for other sources or historical titles.
RANKS = {
    "A": {35: ["KDD", "ICDE"], 47: ["ACM MM"], 51: ["TPAMI"],
          57: ["AAAI", "NeurIPS", "ACL", "CVPR", "ICCV", "ICML", "ICLR"], 70: ["WWW"]},
    "B": {36: ["CIKM"], 45: ["Speech Communication"], 48: ["ICASSP", "INTERSPEECH"],
          52: ["TASLP"], 53: ["TACL"], 58: ["NAACL", "EMNLP", "IJCAI"]},
    "C": {46: ["SPL"], 50: ["ASRU", "SLT"], 54: ["CSL", "ESWA"],
          55: ["KBS"], 56: ["Neurocomputing"]},
}
ALIASES = {
    "ACL": ["Annual Meeting of the Association for Computational Linguistics"],
    "EMNLP": ["Conference on Empirical Methods in Natural Language Processing"],
    "NAACL": ["NAACL-HLT", "Conference of the North American Chapter of the Association for Computational Linguistics"],
    "NeurIPS": ["NIPS", "Advances in Neural Information Processing Systems"],
    "INTERSPEECH": ["Conference of the International Speech Communication Association"],
    "KDD": ["SIGKDD"], "ACM MM": ["ACM Multimedia"], "CVPR": ["Conference on Computer Vision and Pattern Recognition"],
    "TASLP": ["IEEE/ACM TASLP"], "AAAI": ["AAAI Conference on Artificial Intelligence"],
}


def main():
    source = OUT / "venue_sources.tsv"
    pages = {name: (rank, page) for rank, groups in RANKS.items()
             for page, names in groups.items() for name in names}
    rows = []
    for line in source.read_text(encoding="utf8").splitlines():
        abbr, sid, issn, kind, name = line.split("\t")
        rank, page = pages.get(abbr, (None, None))
        rows.append(dict(name=name, abbreviation=abbr, type=kind, aliases=ALIASES.get(abbr, []),
                         openalex_source_ids=[sid], issn_l=issn or None,
                         ccf_rank=rank, ccf_edition="2026" if rank else None,
                         source_url=f"{PDF}#page={page}" if page else None))
    if set(pages) - {r["abbreviation"] for r in rows}:
        raise ValueError("Missing reviewed source")
    save("venues", rows, source_url=PDF, date=date_of(source), edition="CCF 2026",
         ranked=sum(bool(r["ccf_rank"]) for r in rows),
         coverage="Reviewed source IDs from the Kai Yu pilot. Unmapped ranks are unknown.")


if __name__ == "__main__":
    main()

"""Render a filterable relation-level view of verified authors and their evidence."""
from html import escape
import json
import re
from urllib.parse import urlsplit


def text(value):
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", str(value or "")))


def links(urls, label):
    return " ".join(f'<a href="{text(url)}" target="_blank" rel="noopener noreferrer">{label}{i}</a>'
                    for i, url in enumerate(urls, 1) if urlsplit(url).scheme in ("http", "https"))


def render(rows):
    if not any("Citation_Impact" in r or "Pending_Scholars" in r for r in rows):
        return ""
    cards = []
    options = [set(), set(), set()]
    for row in rows:
        if row.get("Is_Self_Citation"):
            continue
        d = row.get("Citation_Impact") or {}
        grade, tone = d.get("impact", "未知"), d.get("sentiment", "未决")
        names, titles = [], []
        for scholar in row.get("Formated Renowned Scholar", []):
            if scholar.get("match_status") != "verified":
                continue
            titles.extend(t.split(" (")[0] for t in scholar["titles"].split(" / "))
            names.append(f"""<div class="verified-byline"><b>{text(scholar['name'])}</b> · {text(scholar['titles'])}
              <br>{text(scholar['institution'])} · {text(scholar.get('identity_reason'))}
              <br>{links(scholar.get('identity_urls', []), '身份来源')}
              {links(scholar['source_urls'].split(' / '), '荣誉来源')}</div>""")
        options[0].add(grade)
        options[1].add(tone)
        options[2].update(titles)
        evidence = []
        for e in sorted(row.get("Citation_Descriptions", []), key=lambda i:i.get("evidence_id") != d.get("strongest_evidence_id")):
            page = f"PDF 第 {e['page']} 页" if e.get("page") else e.get("section", "")
            evidence.append(f"""<p><b>{text(page)} · {text(e.get('purpose'))} · {text(e.get('impact'))} · {text(e.get('sentiment'))}</b>
                {text(e.get('summary'))}</p><blockquote>{text(e.get('sentence'))}</blockquote>""")
        attrs = text(json.dumps([[grade], [tone], titles], ensure_ascii=False))
        cards.append(f"""<details data-filters="{attrs}">
            <summary><b>{text(grade)} · {text(tone)} · {text(d.get('primary_purpose') or '无明确用途')}</b>
            {text(row.get('Paper_Title'))} · 已核验 {len(names)} 人</summary>
            <p>目标作品 · {text(row.get('Citing_Paper'))}</p>
            {''.join(names)}{''.join(evidence) or text(row.get('Citing_Description'))}</details>""")
    selectors = []
    for label, values in zip(("影响", "态度", "荣誉"), options):
        items = "".join(f"<option>{text(v)}</option>" for v in sorted(values))
        selectors.append(f'<label>{label} <select><option value="">全部</option>{items}</select></label>')
    return """
<section id="verified-evidence">
<style>
#verified-evidence{max-width:1200px;margin:24px auto;padding:22px;background:white;color:#243449;border:1px solid #dde6ec;border-radius:14px;font-size:14px;line-height:1.7;overflow-wrap:anywhere}
#verified-evidence select{margin:6px;padding:5px;color:#234;background:white;border:1px solid #ccd8df;border-radius:6px}
#verified-evidence details{border-top:1px solid #e3e9ed;padding:9px 0}
#verified-evidence summary{cursor:pointer}
#verified-evidence summary b{color:#096c65;margin-right:10px}
#verified-evidence blockquote,.verified-byline{padding:10px 16px;border-left:3px solid #269488;background:#f1f8f7;margin:8px 0}
#verified-evidence a{color:#036f91;margin-right:10px}
#verified-evidence [hidden]{display:none!important}
</style>
<h2>学者参与与引用证据</h2>
<p>按非自引关系查看。用途和态度来自施引论文，不能推断为某位署名作者的个人评价。荣誉年份可能晚于论文发表。</p>
""" + "".join(selectors) + '<output></output>' + "".join(cards) + """
<script>
(() => {
 const root=document.getElementById('verified-evidence');
 const filters=[...root.querySelectorAll('select')];
 const cards=[...root.querySelectorAll('details[data-filters]')];
 function apply(){
   let count=0;
   for(const card of cards){
     const values=JSON.parse(card.dataset.filters);
     card.hidden=!filters.every((f,i)=>!f.value || values[i].includes(f.value));
     if(!card.hidden) count++;
   }
   root.querySelector('output').textContent=' 显示 '+count+' / '+cards.length+' 条关系';
 }
 filters.forEach(f=>f.addEventListener('change',apply));
 apply();
})();
</script></section>"""

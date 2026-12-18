from pathlib import Path
p=Path('scripts/yu_ecosystem.py')
s=p.read_text('utf-8-sig')
s=s.replace('class ParallelSurvey:', '''def link_dashboard(output):
    dashboard = output / "scholar_dashboard.html"
    if not (output / "ecosystem/index.html").is_file() or not dashboard.is_file():
        return
    page = dashboard.read_text(encoding="utf8")
    if "ecosystem/index.html" in page:
        return
    link = '<nav style="padding:1em"><a href="ecosystem/index.html">俞凯 · 开源生态与核验记录 →</a></nav>'
    dashboard.write_text(re.sub(r"(?i)<body[^>]*>", lambda m: m[0]+link, page, count=1), encoding="utf8")


class ParallelSurvey:''')
p.write_text(s,'utf8')
p=Path('scripts/run_scholar_pipeline.py')
s=p.read_text('utf-8-sig')
a=s.index('            dashboard = output / "scholar_dashboard.html"')
b=s.index('            return 2 if result',a)
s=s[:a]+'''            if result:
                from scripts.yu_ecosystem import link_dashboard
                link_dashboard(output)
'''+s[b:]
p.write_text(s,'utf8')
p=Path('citationclaw/agent/cli.py')
s=p.read_text('utf8')
s=s.replace('        add_scope_to_report(report, selection, manifest)','''        add_scope_to_report(report, selection, manifest)
        if resume and (output / "ecosystem/index.html").exists():
            from scripts.yu_ecosystem import link_dashboard
            link_dashboard(output)''')
p.write_text(s,'utf8')

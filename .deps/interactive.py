from pathlib import Path
p=Path('scripts/yu_report.py')
s=p.read_text('utf8')
s=s.replace('<article><b>',"""<article data-decision="{x['decision']}" data-overlap="{int(bool(x['overlap']))}"><b>""")
s=s.replace('</section>\'\'\'\nfor i,w', '''<p><label>筛选证据　<select id="filter"><option>全部</option><option>主要发现</option><option>有限评价</option><option>对照或待定</option><option>未见共同作者</option></select></label>　<button id="expand">展开全部原文</button>　<span id="count" aria-live="polite">17 条</span></p></section>\'\'\'
for i,w''')
s=s.replace('</style>','select,button{{font:inherit;font-size:15px;background:#eef6f4;border:1px solid #8ebbb0;border-radius:6px;padding:5px;color:#13453f}} article[hidden]{{display:none}}</style>')
s=s.replace("(D/'index.html').write_text", """page=page.replace('</html>', '''<script>
const q=document.querySelector('#filter'), b=document.querySelector('#expand');
q.onchange=()=>{let n=0;document.querySelectorAll('article').forEach(a=>{
a.hidden=!(q.value==='全部'||q.value===a.dataset.decision||(q.value==='未见共同作者'&&a.dataset.overlap==='0')); if(!a.hidden)n++;
});document.querySelector('#count').textContent=n+' 条';};
b.onclick=()=>{const show=b.textContent.startsWith('展开'); document.querySelectorAll('details').forEach(a=>a.open=show); b.textContent=show?'收起全部原文':'展开全部原文';};
</script></html>''')
assert 'id="filter"' in page
(D/'index.html').write_text""")
p.write_text(s,'utf8')

from playwright.sync_api import sync_playwright
from pathlib import Path
with sync_playwright() as p:
 b=p.chromium.launch(channel='msedge',headless=True)
 page=b.new_page()
 page.goto(Path('data/yu_study/index.html').resolve().as_uri())
 for w in (390,1280):
  page.set_viewport_size({'width':w,'height':880})
  print(w,page.evaluate('document.documentElement.scrollWidth'))
  assert page.evaluate('document.documentElement.scrollWidth')<=w
 for v,n in [('主要发现',8),('有限评价',2),('对照或待定',8),('全部',18)]:
  page.select_option('#filter',label=v)
  assert page.locator('article:visible').count()==n
 page.click('#expand')
 assert page.locator('details[open]').count()==18
 page.get_by_text('查看项目、衍生模型和采集来源 →').click()
 print(page.title())
 b.close()

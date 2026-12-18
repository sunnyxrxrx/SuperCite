(() => {
  const get = id => document.getElementById(id);
  const sections = [...document.querySelectorAll("main > section")];
  const form = document.querySelector("#evidence form");
  const selects = [...form.querySelectorAll("select")];
  const query = form.querySelector("input[type=search]");
  const rows = [...document.querySelectorAll(".relation")].map(node => ({
    node, values: JSON.parse(node.dataset.values), search: node.textContent.toLowerCase()
  }));
  const size = 10;
  let page = 0;
  function apply(focus) {
    const needle = query.value.trim().toLowerCase();
    const matches = rows.filter(({values, search}) =>
      (!get("only").checked || values.person.length) &&
      selects.every(s => !s.value || values[s.id].includes(s.value)) &&
      search.includes(needle));
    if (focus) page = Math.max(0, Math.floor(matches.findIndex(r => r.node === focus) / size));
    const pages = Math.ceil(matches.length / size);
    rows.forEach(r => r.node.hidden = true);
    matches.slice(page*size, (page+1)*size).forEach(r => r.node.hidden = false);
    document.querySelector("output").textContent = matches.length ?
      new Set(matches.map(r => r.node.dataset.paper)).size + " 篇论文 · " + matches.length + " 条关系　" + (page+1) + " / " + pages + " 页" : "未匹配到引用关系";
    get("prev").disabled = page === 0;
    get("next").disabled = page+1 >= pages;
  }
  function reset() {
    page = 0;
    query.value = "";
    selects.forEach(s => s.value = "");
    get("only").checked = false;
    rows.forEach(r => { r.node.open = false; get('results').append(r.node); });
  }
  function navigate() {
    const id = location.hash.slice(1);
    const [kind, index] = id.split("-");
    let section = sections.find(s => s.id === id) || get("overview");
    let focus;
    if (kind === "person" && /^person-\d+$/.test(id) && get(id)) {
      section = get("people");
      focus = get(id);
    } else if (/^(r|author|work)-\d+$/.test(id) || ["confirmed","evidence"].includes(id)) {
      section = get("evidence");
      reset();
      if (kind === "r") focus = get(id);
      if (kind === "work") get("work").value = index;
      if (kind === "author") get("person").value = index;
      get("only").checked = kind === "confirmed";
      apply(focus);
      if (focus) focus.parentNode.prepend(focus);
    }
    sections.forEach(s => s.hidden = s !== section);
    document.querySelectorAll("nav a").forEach(a => {
      if (a.hash === "#" + section.id) a.setAttribute("aria-current","page");
      else a.removeAttribute("aria-current");
    });
    if (focus) focus.open = true;
    window.scrollTo(0,0);
    if (kind === "person" && focus) focus.scrollIntoView({block:"center"});
  }
  function changePage(delta) {
    page += delta;
    apply();
    document.querySelector(".pagination").scrollIntoView({block:"start"});
  }
  get("prev").onclick = () => changePage(-1);
  get("next").onclick = () => changePage(1);
  form.onsubmit = e => e.preventDefault();
  form.oninput = () => { page = 0; apply(); };
  form.onreset = e => { e.preventDefault(); reset(); apply(); };
  window.addEventListener("hashchange", navigate);
  document.addEventListener("click", e => {
    const a = e.target.closest('a[href^="#"]');
    if (a && a.hash === location.hash) navigate();
  });
  const graph = get("graph");
  if (graph) {
    const svg = graph.querySelector("svg");
    const left = graph.querySelectorAll("[data-neighbors]");
    const right = graph.lastElementChild.children;
    const draw = () => {
      if (!graph.offsetWidth) return;
      svg.replaceChildren();
      const width = svg.clientWidth;
      const center = a => a.getBoundingClientRect().top + a.offsetHeight / 2 - svg.getBoundingClientRect().top;
      for (const work of left) {
        for (const id of work.dataset.neighbors.split(" ")) {
          const y1 = center(work), y2 = center(right[id]);
          const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
          path.setAttribute("d", "M0," + y1 + " C" + width*.5 + "," + y1 + " " + width*.5 + "," + y2 + " " + width + "," + y2);
          path.classList.toggle("active", [work,right[id]].some(a => a.matches(":hover,:focus")));
          svg.append(path);
        }
      }
    };
    new ResizeObserver(draw).observe(graph);
    for (const type of ["mouseover","mouseout","focusin","focusout"]) graph.addEventListener(type,draw);
  }
  navigate();
})();
const select = selector => document.querySelector(selector);
const config = document.body.dataset;
const paper = select("#paper");
const sheet = select(".sheet");
const field = select("#number");
const total = Number(field.max);
const source = new URL(paper.src);
const marks = select("#marks");
const mark = select("#mark");
const entries = select("#marks nav");
const saved = new Set([...entries.children].map(a => Number(a.dataset.page)));
const statusLine = select("#status");
let page = Number(field.value);
let zoom = 100;
let loading = true;
let savingMark = false;
let progressQueue = Promise.resolve();

try {
  if (localStorage.getItem("bs-theme") === "dark") document.documentElement.dataset.theme = "dark";
} catch { /* Reader works with storage disabled. */ }

function controls() {
  select("#prev").disabled = loading || page === 1;
  select("#next").disabled = loading || page === total;
  field.disabled = loading;
  mark.disabled = loading || savingMark;
  const active = saved.has(page);
  mark.setAttribute("aria-pressed", active);
  mark.title = active ? "Убрать закладку" : "Добавить закладку";
  mark.setAttribute("aria-label", mark.title);
  select("#marks b").textContent = saved.size;
  select("#marks p").hidden = saved.size !== 0;
  for (const entry of entries.children) {
    if (Number(entry.dataset.page) === page) entry.setAttribute("aria-current", "page");
    else entry.removeAttribute("aria-current");
  }
}

function resize(nextZoom = zoom) {
  if (!paper.naturalWidth) return;
  zoom = Math.min(350, Math.max(75, nextZoom));
  const padding = parseFloat(getComputedStyle(sheet).paddingLeft) * 2;
  const ratio = paper.naturalWidth / paper.naturalHeight;
  const width = Math.min(sheet.clientWidth - padding, (sheet.clientHeight - padding) * ratio);
  paper.style.width = Math.max(1, width * zoom / 100) + "px";
  paper.classList.add("ready");
  select("#reset").textContent = zoom + "%";
  select("#smaller").disabled = zoom === 75;
  select("#larger").disabled = zoom === 350;
  sheet.scrollLeft = (sheet.scrollWidth - sheet.clientWidth) / 2;
}

async function post(url, data) {
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "X-CSRF-Token": config.token,
      "Content-Type": "application/json",
      "Accept": "application/json"
    },
    body: JSON.stringify({ ...data, version: config.version }),
    keepalive: true
  });
  if (!response.ok || response.redirected) throw new Error("Save failed");
}

function showPage() {
  loading = false;
  controls();
  resize();
  sheet.scrollTop = 0;
  select("#progress").value = page;
  paper.alt = "Страница " + page + " из " + total;
  paper.removeAttribute("aria-busy");
  const number = page;
  statusLine.textContent = "Сохраняем страницу…";
  // Persist only successfully displayed pages and prevent out-of-order writes.
  progressQueue = progressQueue.then(async () => {
    try {
      await post(config.progress, { page: number });
      if (page === number) statusLine.textContent = "Страница " + page + " сохранена";
    } catch {
      if (page === number) statusLine.textContent = "Не удалось сохранить страницу. Обновите вкладку.";
    }
  });
}

function failed() {
  paper.hidden = true;
  select("#issue").hidden = false;
  statusLine.textContent = "Страница " + page + " недоступна";
  loading = false;
  controls();
  mark.disabled = true;
}

function turn(number) {
  if (loading || !Number.isInteger(number) || number < 1 || number > total) return;
  field.value = number;
  if (number === page && !paper.hidden) return;
  page = number;
  loading = true;
  controls();
  statusLine.textContent = "Загружаем страницу…";
  paper.setAttribute("aria-busy", "true");
  select("#issue").hidden = true;
  paper.hidden = false;
  history.replaceState(null, "", "?page=" + page);
  source.pathname = source.pathname.replace(/\d+\.png$/, page + ".png");
  paper.src = source.href;
}

mark.addEventListener("click", async () => {
  const number = page;
  const add = !saved.has(number);
  savingMark = true;
  controls();
  try {
    await post(config.bookmark, { page: number, saved: add });
    if (add) {
      saved.add(number);
      const link = document.createElement("a");
      link.href = "?page=" + number;
      link.dataset.page = number;
      link.textContent = "Страница " + number;
      const next = [...entries.children].find(entry => Number(entry.dataset.page) > number);
      entries.insertBefore(link, next || null);
    } else {
      saved.delete(number);
      entries.querySelector('[data-page="' + number + '"]').remove();
    }
    if (page === number) statusLine.textContent = add ? "Закладка добавлена" : "Закладка удалена";
  } catch {
    statusLine.textContent = "Закладка не сохранена. Обновите вкладку.";
  } finally {
    savingMark = false;
    controls();
  }
});

entries.addEventListener("click", event => {
  const link = event.target.closest("a");
  if (!link || event.ctrlKey || event.metaKey || loading) return;
  event.preventDefault();
  marks.open = false;
  turn(Number(link.dataset.page));
});
document.addEventListener("click", event => {
  if (!marks.contains(event.target)) marks.open = false;
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape") marks.open = false;
  if (event.target === field || event.altKey || event.metaKey || event.ctrlKey) return;
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    turn(page + (event.key === "ArrowLeft" ? -1 : 1));
  }
});
select(".turn").addEventListener("submit", event => {
  event.preventDefault();
  turn(field.valueAsNumber);
});
select("#prev").addEventListener("click", () => turn(page - 1));
select("#next").addEventListener("click", () => turn(page + 1));
select("#smaller").addEventListener("click", () => resize(zoom - 25));
select("#larger").addEventListener("click", () => resize(zoom + 25));
select("#reset").addEventListener("click", () => resize(100));
window.addEventListener("resize", () => resize());
controls();
paper.addEventListener("load", showPage);
paper.addEventListener("error", failed);
if (paper.complete) paper.naturalWidth ? showPage() : failed();

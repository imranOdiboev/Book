const select = selector => document.querySelector(selector);
select("#theme")?.addEventListener("click", () => {
  const html = document.documentElement;
  html.dataset.theme = html.dataset.theme === "dark" ? "light" : "dark";
  try { localStorage.setItem("bs-theme", html.dataset.theme); } catch {}
});
select("#show-qr")?.addEventListener("click", () => select("#qr-dialog").showModal());
const shelf = select(".books");
const views = select(".views");
const controls = document.querySelectorAll("[data-view]");
const search = select(".search input");
if (search) {
  const narrow = matchMedia("(max-width: 375px)");
  const placeholder = search.placeholder;
  const labelSearch = () => { search.placeholder = narrow.matches ? "Название или автор" : placeholder; };
  narrow.addEventListener("change", labelSearch);
  labelSearch();
}

function setView(mode) {
  if (!shelf) return;
  shelf.classList.toggle("list", mode === "list");
  controls.forEach(button => button.setAttribute("aria-pressed", button.dataset.view === mode));
}

if (views && shelf) {
  views.hidden = false;
  try { setView(localStorage.getItem("bookshelf-view") || "grid"); } catch {}
  for (const button of controls) {
    button.addEventListener("click", () => {
      setView(button.dataset.view);
      try { localStorage.setItem("bookshelf-view", button.dataset.view); } catch {}
    });
  }
}
document.querySelectorAll(".filters select").forEach(field =>
  field.addEventListener("change", () => field.form.requestSubmit())
);

function announce(message, type) {
  const box = document.createElement("div");
  box.className = "notice " + type;
  box.textContent = message;
  select(".notices").replaceChildren(box);
  setTimeout(() => box.remove(), 4000);
}
document.querySelectorAll(".notice").forEach(box => setTimeout(() => box.remove(), 4000));

// Signed-cookie updates must run in order or a second tap can overwrite the first.
let queue = Promise.resolve();
async function save(form, button) {
  try {
    const response = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: {Accept: "application/json"},
    });
    const data = await response.json();
    if (!response.ok) {
      announce(data.error || "Обновите страницу и повторите действие.", "error");
      return;
    }
    const label = data.favorite ? "Убрать из избранного" : "Добавить в избранное";
    button.setAttribute("aria-label", label + " — " + button.dataset.book);
    button.setAttribute("aria-pressed", data.favorite);
    const caption = button.querySelector("span");
    if (caption) caption.textContent = data.favorite ? "В избранном" : "В избранное";
    const count = select("#saved-count");
    count.textContent = data.favorites_count;
    count.hidden = !data.favorites_count;
    if (shelf?.dataset.favorites === "yes" && !data.favorite) location.reload();
  } catch {
    announce("Не удалось обновить избранное. Проверьте соединение.", "error");
  } finally {
    button.disabled = false;
  }
}
document.querySelectorAll(".favorite").forEach(form => form.addEventListener("submit", event => {
  event.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  queue = queue.then(() => save(form, button));
}));
window.addEventListener("pageshow", event => {
  if (event.persisted) location.reload();
});

select("#delete")?.addEventListener("click", () => select("#confirmation").showModal());
const back = select("[data-back]");
if (back && document.referrer) {
  const previous = new URL(document.referrer);
  if (previous.origin === location.origin && ["/", "/favorites"].includes(previous.pathname)) {
    back.href = previous.href;
    if (previous.pathname === "/favorites") back.lastChild.textContent = "К избранному";
  }
}

const file = select("#cover");
if (file) {
  const preview = select("#preview");
  const original = preview.getAttribute("src");
  const remove = select("[name=remove_cover]");
  let url;
  file.addEventListener("change", () => {
    URL.revokeObjectURL(url);
    const image = file.files[0];
    if (image?.size > 5 * 1024 * 1024) {
      announce("Выберите обложку до 5 МБ.", "error");
      file.value = "";
    }
    url = file.files.length ? URL.createObjectURL(image) : null;
    preview.hidden = !(url || original);
    if (!preview.hidden) preview.src = url || original;
    if (remove) remove.checked = false;
  });
  remove?.addEventListener("change", () => {
    if (remove.checked) {
      file.value = "";
      preview.hidden = true;
    } else {
      preview.src = original;
      preview.hidden = false;
    }
  });
}
document.querySelectorAll(".cover img").forEach(image => {
  image.addEventListener("error", () => image.remove());
  if (image.complete && !image.naturalWidth) image.remove();
});

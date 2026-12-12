const fragment = "X-Obox-Comments-Fragment";
const pending = new WeakSet();
const initialized = new WeakSet();

async function request(url, { method = "GET", csrf, data, signal } = {}) {
  const headers = { [fragment]: "true" };
  if (csrf) headers["X-CSRF-Token"] = csrf;
  if (data !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(url, { method, headers, body: JSON.stringify(data), signal });
  if (!response.ok) {
    const failure = await response.json().catch(() => null);
    throw new Error(failure?.error?.message ?? "");
  }
  return response;
}

async function load(url, selector) {
  const response = await request(url);
  const page = new DOMParser().parseFromString(await response.text(), "text/html");
  const result = page.querySelector(selector);
  if (!result) throw new Error();
  return result;
}

async function perform(root, fallback, work) {
  if (pending.has(root)) return;
  pending.add(root);
  root.setAttribute("aria-busy", "true");
  const error = root.querySelector("[data-comments-error]");
  if (error) error.hidden = true;
  try {
    await work();
  } catch (failure) {
    if (error) {
      error.textContent = failure.message || fallback;
      error.hidden = false;
    }
  } finally {
    pending.delete(root);
    root.removeAttribute("aria-busy");
  }
}

function closeComments(panel, focus = false) {
  const button = panel.closest(".record-detail").querySelector("[data-comments-open]");
  panel.hidden = true;
  button.setAttribute("aria-expanded", "false");
  if (focus) button.focus();
}

function openComments(button, status) {
  const detail = button.closest(".record-detail");
  const panel = detail.querySelector(".record-comments");
  const history = detail.querySelector(".record-history");
  if (history) {
    history.hidden = true;
    detail.querySelector("[data-history-open]").setAttribute("aria-expanded", "false");
  }
  panel.hidden = false;
  panel.focus({ preventScroll: window.matchMedia("(min-width: 48rem)").matches });
  button.setAttribute("aria-expanded", "true");
  const error = panel.querySelector("[data-comments-load-error]");
  error.hidden = true;
  const url = new URL(button.href);
  if (["open", "resolved", "all"].includes(status)) url.searchParams.set("status", status);
  const mount = panel.querySelector("[data-comments-content]");
  if (pending.has(panel)) return;
  pending.add(panel);
  load(url, "[data-comment-thread]")
    .then((thread) => mount.replaceChildren(thread))
    .catch(() => {
      mount.replaceChildren();
      error.hidden = false;
    })
    .finally(() => pending.delete(panel));
}

async function refreshThread(root, url, anchor) {
  const thread = await load(url, "[data-comment-thread]");
  root.replaceWith(thread);
  const focus = anchor && thread.querySelector(`[data-comment-id="${anchor}"] button`);
  (focus || thread.querySelector("[data-comment-filter] input")).focus({ preventScroll: true });
}

function mutate(root, url, method, data, anchor) {
  return perform(root, root.dataset.actionError, async () => {
    await request(url, { method, csrf: root.dataset.csrf, data });
    await refreshThread(root, root.dataset.url, anchor);
  });
}

async function loadMore(root, link, selector, list, more) {
  const page = await load(link.href, selector);
  root.querySelector(list).append(...page.querySelector(list).children);
  const next = page.querySelector(more);
  if (next) link.href = next.href;
  else link.remove();
}

function init() {
  const trigger = document.querySelector("[data-comments-auto]");
  if (trigger && !initialized.has(trigger)) {
    initialized.add(trigger);
    openComments(trigger, trigger.dataset.status);
  }
}

document.addEventListener("htmx:afterSwap", (event) => {
  if (event.detail.target.id === "record-history") {
    const panel = document.querySelector(".record-comments:not([hidden])");
    if (panel) closeComments(panel);
  }
  init();
});

document.addEventListener("click", (event) => {
  if (!(event.target instanceof Element)) return;
  const open = event.target.closest("[data-comments-open]");
  if (open && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
    event.preventDefault();
    openComments(open);
    return;
  }
  const close = event.target.closest("[data-comments-close]");
  if (close) closeComments(close.closest(".record-comments"), true);
  const root = event.target.closest("[data-comment-thread]");
  const action = event.target.closest("[data-comment-action]");
  const older = event.target.closest("[data-comments-more]");
  if (root && action) {
    if (action.dataset.confirm && !window.confirm(action.dataset.confirm)) return;
    mutate(root, action.dataset.commentAction, action.dataset.method, undefined,
      action.closest("[data-comment-id]")?.dataset.commentId);
  } else if (root && older) {
    event.preventDefault();
    perform(root, root.dataset.loadError, () => loadMore(root, older,
      "[data-comment-thread]", "[data-comment-entries]", "[data-comments-more]"));
  }
});

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (form.matches("[data-comment-filter]")) {
    event.preventDefault();
    const root = form.closest("[data-comment-thread]");
    const url = new URL(form.action);
    url.search = new URLSearchParams(new FormData(form));
    perform(root, root.dataset.loadError, () => refreshThread(root, url));
  } else if (form.matches("[data-comment-form]")) {
    event.preventDefault();
    const root = form.closest("[data-comment-thread]");
    const values = new FormData(form);
    const input = { text: values.get("text") };
    if (form.dataset.method === "POST") {
      if (form.dataset.parent) input.parentId = form.dataset.parent;
      if (values.has("attachments")) input.attachments = JSON.parse(values.get("attachments"));
    }
    mutate(root, form.dataset.url, form.dataset.method, input, form.closest("[data-comment-id]")?.dataset.commentId);
  }
});

document.addEventListener("change", (event) => {
  const select = event.target;
  if (select.matches("[data-comment-filter] select")) {
    select.form.requestSubmit();
  }
});

document.addEventListener("keydown", (event) => {
  const target = event.target;
  const editor = target.closest("[data-comment-form]");
  if (!editor) return;
  const input = editor.querySelector("[data-comment-text]");
  if (target === input && event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    editor.requestSubmit();
  }
});


init();

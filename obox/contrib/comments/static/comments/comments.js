const fragment = "X-Obox-Comments-Fragment";
const pending = new WeakSet();
const initialized = new WeakSet();
const mentions = new WeakMap();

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

async function updateUnread(bell) {
  if (!bell) return;
  try {
    const response = await request(`${bell.dataset.url}/count`);
    const { unread } = await response.json();
    const badge = bell.querySelector("[data-unread]");
    badge.textContent = new Intl.NumberFormat(document.documentElement.lang).format(unread);
    badge.hidden = unread === 0;
  } catch {
    // The inbox link remains available if the badge cannot load.
  }
}

async function openInbox(bell) {
  if (!bell.open) return;
  const target = bell.querySelector("[data-inbox-mount]");
  try {
    target.replaceChildren(await load(bell.dataset.url, "[data-comment-inbox]"));
    await updateUnread(bell);
  } catch {
    const link = document.createElement("a");
    link.href = bell.dataset.url;
    link.textContent = bell.querySelector("summary").getAttribute("aria-label");
    target.replaceChildren(link);
  }
}

function init() {
  const bell = document.querySelector("[data-comment-bell]");
  if (bell && !initialized.has(bell)) {
    initialized.add(bell);
    bell.addEventListener("toggle", () => openInbox(bell));
    updateUnread(bell);
  }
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
  const more = event.target.closest("[data-notifications-more]");
  if (more) {
    event.preventDefault();
    const inbox = more.closest("[data-comment-inbox]");
    perform(inbox, inbox.querySelector("[data-comments-error]").dataset.message,
      () => loadMore(inbox, more, "[data-comment-inbox]", "[data-notification-items]", "[data-notifications-more]"));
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
  } else if (form.matches("[data-notification-form]")) {
    event.preventDefault();
    const inbox = form.closest("[data-comment-inbox]");
    perform(inbox, inbox.querySelector("[data-comments-error]").dataset.message, async () => {
      const response = await request(form.action, { method: "POST", csrf: inbox.dataset.csrf });
      const { location } = await response.json();
      if (location) {
        window.location.assign(location);
      } else {
        inbox.replaceWith(await load(inbox.dataset.url, "[data-comment-inbox]"));
        await updateUnread(document.querySelector("[data-comment-bell]"));
      }
    });
  }
});

document.addEventListener("change", (event) => {
  const select = event.target;
  if (select.matches("[data-comment-follow]")) {
    const root = select.closest("[data-comment-thread]");
    const level = select.value;
    select.selectedIndex = [...select.options].findIndex((option) => option.defaultSelected);
    mutate(root, `${root.dataset.base}/following`, "PUT", { level });
  } else if (select.matches("[data-comment-filter] select")) {
    select.form.requestSubmit();
  }
});

function clearMentions(input) {
  const previous = mentions.get(input);
  if (previous) {
    previous.controller.abort();
    clearTimeout(previous.timer);
    mentions.delete(input);
  }
  const options = input.form.querySelector("[data-mention-options]");
  options.hidden = true;
  options.replaceChildren();
  return options;
}

document.addEventListener("input", (event) => {
  const input = event.target;
  if (!input.matches("[data-comment-text]")) return;
  const options = clearMentions(input);
  const end = input.selectionStart;
  const match = /(?:^|\s)@([^\s@[\]]*)$/u.exec(input.value.slice(0, end));
  if (!match) return;
  const start = end - match[1].length - 1;
  const controller = new AbortController();
  const timer = setTimeout(async () => {
    const root = input.closest("[data-comment-thread]");
    const url = new URL(`${root.dataset.base}/comments/mentions`, window.location.origin);
    url.searchParams.set("q", match[1]);
    try {
      const response = await request(url, { signal: controller.signal });
      const people = await response.json();
      if (controller.signal.aborted) return;
      for (const person of people) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "btn btn-sm";
        button.textContent = `@${person.username}`;
        button.addEventListener("click", () => {
          input.setRangeText(`@[${person.id}] `, start, end, "end");
          clearMentions(input);
          input.focus();
        });
        options.append(button);
      }
      options.hidden = people.length === 0;
    } catch {
      if (!controller.signal.aborted) clearMentions(input);
    }
  }, 150);
  mentions.set(input, { controller, timer });
});

document.addEventListener("keydown", (event) => {
  const target = event.target;
  const editor = target.closest("[data-comment-form]");
  if (!editor) return;
  const input = editor.querySelector("[data-comment-text]");
  const options = editor.querySelector("[data-mention-options]");
  if (target === input && event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    clearMentions(input);
    editor.requestSubmit();
  } else if (event.key === "Escape" && !options.hidden) {
    clearMentions(input);
    input.focus();
  } else if (["ArrowDown", "ArrowUp"].includes(event.key) && !options.hidden && (target === input || options.contains(target))) {
    event.preventDefault();
    const buttons = [...options.querySelectorAll("button")];
    const current = buttons.indexOf(target);
    const next = current + (event.key === "ArrowDown" ? 1 : -1);
    (buttons[next] ?? input).focus();
  }
});

document.addEventListener("focusout", (event) => {
  const editor = event.target.closest("[data-comment-form]");
  if (editor && !editor.contains(event.relatedTarget)) clearMentions(editor.querySelector("[data-comment-text]"));
});

init();

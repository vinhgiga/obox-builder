import { calendarOwner } from "./datepicker.js";
import { GridFind } from "./grid-find.js";

const htmx = window.htmx;
const messages = new WeakMap();
const number = new Intl.NumberFormat(document.documentElement.lang || undefined);
function translate(node, message) {
  return messages.get(node.closest("[data-grid]"))?.[message] ?? message;
}

const initial = document.getElementById("obox-imports");
for (const moduleName of Object.keys(JSON.parse(initial?.textContent ?? "{}").imports ?? {})) {
  import(moduleName);
}

document.addEventListener("htmx:beforeSwap", (event) => {
  const { target, xhr } = event.detail;
  const grid = target?.closest("[data-grid]");
  if (grid && xhr.status >= 400) {
    const error = grid.querySelector("[data-grid-error]");
    const page = new DOMParser().parseFromString(xhr.responseText, "text/html");
    error.textContent = page.querySelector("[role=alert]")?.textContent ?? translate(grid, "Could not load records.");
    error.hidden = false;
  } else if (target?.id === "shell" && [401, 403, 404, 409, 422].includes(xhr.status)) {
    event.detail.shouldSwap = true;
  }
});

document.addEventListener("htmx:sendError", (event) => {
  const error = event.target.closest("[data-grid]")?.querySelector("[data-grid-error]");
  if (!error) return;
  error.textContent = translate(error, "Could not load records. Try again.");
  error.hidden = false;
});

const pending = new WeakMap();
const finders = new WeakMap();
const findTimers = new WeakMap();
const groupLoads = new WeakMap();
let viewsOpen = true;
const textOperators = ["contains", "startsWith", "endsWith"];
const orderedOperators = ["lt", "lte", "gt", "gte"];
const directionLabels = {
  text: ["A → Z", "Z → A"], number: ["Low → high", "High → low"],
  date: ["Oldest → newest", "Newest → oldest"], datetime: ["Oldest → newest", "Newest → oldest"],
};

function markMenu(menu, count) {
  if (!menu) return;
  menu.classList.toggle("is-active", Boolean(count));
  const badge = menu.querySelector("[data-menu-count]");
  if (badge) {
    badge.hidden = !count;
    badge.textContent = number.format(count);
  }
}

function syncColumns(grid) {
  const fields = [...grid.querySelectorAll("[data-column-toggle]")];
  const order = fields.map((field) => field.dataset.columnToggle);
  const hidden = new Set(fields.filter((field) => !field.checked).map((field) => field.dataset.columnToggle));
  const pinned = new Set([...grid.querySelectorAll('[data-column-pin][aria-pressed="true"]')]
    .map((button) => button.dataset.columnPin));
  const displayOrder = [...pinned, ...order.filter((name) => !pinned.has(name))];
  const view = grid.querySelector("[data-view]");
  const grouped = new Set(view ? JSON.parse(JSON.parse(view.dataset.view).q).by ?? [] : []);
  for (const row of grid.querySelectorAll(".grid-row")) {
    const cells = new Map([...row.children].map((cell) => [cell.dataset.column, cell]));
    let next = row.querySelector(":scope > .grid-index")?.nextElementSibling ?? row.firstElementChild;
    let pinIndex = 0;
    for (const name of displayOrder) {
      const cell = cells.get(name);
      if (!cell) continue;
      cell.hidden = hidden.has(name);
      cell.classList.toggle("grid-grouped-column", grouped.has(name));
      const pin = cell.classList.toggle("pin-left", pinned.has(name));
      if (pin && !cell.hidden) cell.style.setProperty("--pin-index", pinIndex++);
      else cell.style.removeProperty("--pin-index");
      if (cell !== next) row.insertBefore(cell, next);
      next = cell.nextElementSibling;
    }
  }
  const menu = grid.querySelector("[data-menu=fields]");
  markMenu(menu, hidden.size);
  menu.querySelector("[data-fields-action=hide]").disabled = hidden.size === fields.length;
  menu.querySelector("[data-fields-action=show]").disabled = !hidden.size;
  return { order, hidden: [...hidden], pinned: [...pinned] };
}

function columnPreference(grid, preference) {
  try {
    const key = "obox:grid:fields:" + grid.dataset.path.split("?", 1)[0];
    if (preference) sessionStorage.setItem(key, JSON.stringify(preference));
    else {
      const saved = JSON.parse(sessionStorage.getItem(key) ?? "{}");
      return Array.isArray(saved) ? { hidden: saved } : saved;
    }
  } catch {
    // The controls still work when session storage is unavailable.
  }
  return {};
}

function updateColumns(grid) {
  columnPreference(grid, syncColumns(grid));
  finders.get(grid)?.sync();
}

function reorder(item, target, after) {
  if (after) target.after(item);
  else target.before(item);
  const grid = item.closest("[data-grid]");
  if (item.matches(".grid-field")) updateColumns(grid);
  else refresh(grid);
}

let dragged;
let dropTarget;

function clearDrop() {
  dropTarget?.classList.remove("grid-drop-before", "grid-drop-after");
  dropTarget = null;
}

document.addEventListener("dragstart", (event) => {
  const grip = event.target.closest("[data-grip]");
  if (!grip) return;
  dragged = grip.closest("[data-reorder-item]");
  event.dataTransfer.effectAllowed = "move";
  event.dataTransfer.setData("text/plain", grip.getAttribute("aria-label"));
  event.dataTransfer.setDragImage(dragged, 12, 12);
  dragged.classList.add("grid-dragging");
});

document.addEventListener("dragover", (event) => {
  if (!dragged) return;
  const item = event.target.closest("[data-reorder-item]");
  clearDrop();
  if (!item || item === dragged || item.parentElement !== dragged.parentElement) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = "move";
  const { top, height } = item.getBoundingClientRect();
  item.classList.add(event.clientY < top + height / 2 ? "grid-drop-before" : "grid-drop-after");
  dropTarget = item;
});

document.addEventListener("drop", (event) => {
  if (!dropTarget || !dropTarget.contains(event.target)) return;
  event.preventDefault();
  reorder(dragged, dropTarget, dropTarget.classList.contains("grid-drop-after"));
  clearDrop();
});

document.addEventListener("dragend", () => {
  dragged?.classList.remove("grid-dragging");
  dragged = null;
  clearDrop();
});

document.addEventListener("keydown", (event) => {
  const grip = event.target.closest("[data-grip]");
  if (!grip || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
  event.preventDefault();
  const item = grip.closest("[data-reorder-item]");
  const after = event.key === "ArrowDown";
  const sibling = after ? "nextElementSibling" : "previousElementSibling";
  let target = item[sibling];
  while (target?.hidden) target = target[sibling];
  if (target) {
    reorder(item, target, after);
    grip.focus();
  }
});

function filterColumns(input) {
  const menu = input.closest("[data-menu]");
  const term = input.value.trim().toLowerCase();
  let matches = 0;
  for (const item of menu.querySelectorAll(".grid-field")) {
    item.hidden = !item.textContent.toLowerCase().includes(term);
    matches += Number(!item.hidden);
  }
  menu.querySelector("[data-no-fields]").hidden = Boolean(matches);
}

function syncViews(grid) {
  const toggle = grid.querySelector("[data-views-toggle]");
  if (!toggle) return;
  toggle.setAttribute("aria-expanded", String(viewsOpen));
  grid.querySelector("#grid-views").hidden = !viewsOpen;
}

function addItem(grid, kind, list) {
  const item = grid.querySelector("[data-" + kind + "-template]").content.firstElementChild.cloneNode(true);
  list.append(item);
  return item;
}

function configureFilter(grid, where) {
  if (!where || !Object.keys(where).length) return;
  const root = grid.querySelector("[data-filter-group][data-depth='0']");
  if (!root) return;
  const entries = Object.entries(where);
  const join = entries.length === 1 && ["AND", "OR"].includes(entries[0][0]) ? entries[0][0] : null;
  const clauses = join ? where[join] : entries.map(([key, value]) => ({ [key]: value }));
  root.dataset.logic = join ?? "AND";
  for (const clause of [clauses].flat()) {
    const item = addItem(grid, "condition", root.querySelector(":scope > [data-conditions]"));
    const [name, raw] = Object.entries(clause)[0] ?? [];
    const field = item.querySelector("[data-field]");
    const control = item.querySelector("[data-operator]");
    const operators = raw && typeof raw === "object" ? raw : { equals: raw };
    const [operator, value] = Object.entries(operators)[0] ?? [];
    field.value = name;
    control.value = operator;
    // Keep advanced DSL clauses intact on sort, regroup and pagination.
    if (!field.value || !control.value || Object.keys(clause).length !== 1 ||
        Object.keys(operators).length !== 1 || typeof value === "object" || value === "") {
      item.dataset.clause = JSON.stringify(clause);
      const code = document.createElement("code");
      code.textContent = item.dataset.clause;
      item.querySelector(".grid-filter-row").replaceChildren(code, item.querySelector("[data-remove]"));
      continue;
    }
    filterInput(item);
    const input = field.selectedOptions[0].dataset.kind === "boolean"
      ? item.querySelector("[data-boolean]")
      : item.querySelector("obox-datepicker input");
    input.value = String(value);
  }
  const { count } = readFilter(root);
  markMenu(root.closest("[data-grid-form]").querySelector("[data-menu=filter]"), count);
}

function updatePicker(menu) {
  const picker = menu.querySelector("[data-order-picker]");
  const chosen = new Set([...menu.querySelectorAll("[data-order-field]")].map((field) => field.value));
  const term = picker.querySelector("input").value.trim().toLowerCase();
  let matches = 0;
  for (const choice of picker.querySelectorAll("[data-order-choice]")) {
    choice.hidden = chosen.has(choice.dataset.orderChoice) || !choice.textContent.toLowerCase().includes(term);
    matches += Number(!choice.hidden);
  }
  picker.querySelector("[data-order-empty]").hidden = Boolean(matches);
}

function togglePicker(menu, open, focus = true) {
  const button = menu.querySelector("[data-order-add]");
  const picker = menu.querySelector("[data-order-picker]");
  button.setAttribute("aria-expanded", String(open));
  picker.hidden = !open;
  if (open) {
    const input = picker.querySelector("input");
    input.value = "";
    updatePicker(menu);
    input.focus();
  } else if (focus) button.focus();
}

function readOrder(form, kind) {
  const menu = form.querySelector("[data-menu=" + kind + "]");
  if (!menu) return [];
  const fields = [...menu.querySelectorAll("[data-order-field]")];
  const chosen = fields.map((field) => field.value).filter(Boolean);
  const limit = kind === "group" ? 3 : 50;
  const add = menu.querySelector("[data-order-add]");
  add.hidden = chosen.length >= Math.min(limit, menu.querySelectorAll("[data-order-choice]").length);
  for (const field of fields) {
    for (const option of field.options) {
      option.disabled = option.value !== field.value && chosen.includes(option.value);
    }
    const direction = field.closest("[data-order-rule]").querySelector("[data-direction]");
    const labels = directionLabels[field.selectedOptions[0]?.dataset.kind] ?? ["Ascending", "Descending"];
    direction.disabled = !field.value;
    direction.options[0].text = translate(form, labels[0]);
    direction.options[1].text = translate(form, labels[1]);
  }
  markMenu(menu, chosen.length);
  if (kind === "group") {
    const labels = form.closest("[data-grid]").dataset.groupLabels;
    const label = labels ? JSON.parse(labels)[chosen.length] : chosen.length
      ? `Grouped by ${chosen.length} ${chosen.length === 1 ? "field" : "fields"}` : "Group";
    menu.querySelector("[data-menu-label]").textContent = label;
    menu.querySelector("summary").setAttribute("aria-label", label);
    menu.querySelector("summary").title = label;
    menu.querySelector("[data-group-actions]").hidden = !chosen.length;
    add.querySelector("span").textContent = translate(form, chosen.length ? "Add subgroup" : "Add group field");
  }
  if (!menu.querySelector("[data-order-picker]").hidden) {
    if (add.hidden) togglePicker(menu, false, false);
    else updatePicker(menu);
  }
  return fields.filter((field) => field.value).map((field) => ({
    [field.value]: field.closest("[data-order-rule]").querySelector("[data-direction]").value,
  }));
}

function configure(grid) {
  if (grid.hasAttribute("data-grid-ready")) return;
  grid.setAttribute("data-grid-ready", "");
  messages.set(grid, JSON.parse(grid.dataset.messages ?? "{}"));
  const form = grid.querySelector("[data-grid-form]");
  const { hidden, order = [], pinned } = columnPreference(grid);
  const list = form.querySelector(".grid-field-list");
  const fields = new Map([...list.querySelectorAll("[data-column-toggle]")]
    .map((field) => [field.dataset.columnToggle, field]));
  if (hidden) for (const control of fields.values()) control.checked = !hidden.includes(control.dataset.columnToggle);
  if (pinned) {
    for (const button of list.querySelectorAll("[data-column-pin]")) {
      button.setAttribute("aria-pressed", String(pinned.includes(button.dataset.columnPin)));
    }
  }
  for (const name of new Set([...order, ...fields.keys()])) {
    const item = fields.get(name)?.closest(".grid-field");
    if (item) list.append(item);
  }
  const initial = JSON.parse(grid.dataset.query);
  const sort = JSON.parse(grid.dataset.sort ?? "[]");
  configureFilter(grid, initial.where);
  for (const [kind, terms] of [["group", initial.by ? initial.orderBy ?? [] : []], ["sort", sort]]) {
    const list = form.querySelector("[data-order-rules=" + kind + "]");
    if (!list) continue;
    for (const term of terms) {
      const [name, direction] = Object.entries(term)[0];
      const item = addItem(grid, kind, list);
      const field = item.querySelector("[data-order-field]");
      field.value = name;
      if (!field.value) item.remove();
      else item.querySelector("[data-direction]").value = direction.sort ?? direction;
    }
    readOrder(form, kind);
  }
  syncColumns(grid);
  syncViews(grid);
  if (grid.querySelector("[data-search]")) {
    finders.set(grid, new GridFind(grid, syncColumns, (message) => translate(grid, message)));
  }
}

function filterInput(rule) {
  const field = rule.querySelector("[data-field]").selectedOptions[0];
  const operator = rule.querySelector("[data-operator]");
  const picker = rule.querySelector("obox-datepicker");
  const input = rule.querySelector("[data-value]");
  const boolean = rule.querySelector("[data-boolean]");
  const kind = field.dataset.kind;
  const date = ["date", "datetime"].includes(kind);
  const dateLabels = { equals: "Is on", not: "Is not on", lt: "Before", lte: "On or before", gt: "After", gte: "On or after" };
  for (const option of operator.options) {
    option.dataset.label ??= option.text;
    option.text = date && dateLabels[option.value] ? translate(rule, dateLabels[option.value]) : option.dataset.label;
    option.hidden = option.disabled = kind === "attachment"
      ? !["empty", "notEmpty"].includes(option.value)
      : (textOperators.includes(option.value) && kind !== "text") ||
        (orderedOperators.includes(option.value) && !["text", "number", "date", "datetime"].includes(kind));
  }
  if (operator.selectedOptions[0].disabled) operator.value = kind === "attachment" ? "empty" : "equals";
  operator.disabled = !field.value;
  input.type = kind === "number" ? "number" : "text";
  input.step = kind === "number" ? "any" : "1";
  picker.setKind(kind === "datetime" ? "datetime-local" : date ? "date" : "");
  const needsValue = field.value && !["empty", "notEmpty"].includes(operator.value);
  input.disabled = picker.hidden = !needsValue || kind === "boolean";
  boolean.hidden = !needsValue || kind !== "boolean";
}

function comparison(rule) {
  const field = rule.querySelector("[data-field]").selectedOptions[0];
  if (!field.value) return;
  const { kind, relation, many } = field.dataset;
  const operator = rule.querySelector("[data-operator]").value;
  const text = rule.querySelector(kind === "boolean" ? "[data-boolean]" : "obox-datepicker").value;
  let predicate;
  if (operator === "empty" || operator === "notEmpty") {
    const empty = operator === "empty";
    predicate = kind === "attachment" ? { isEmpty: empty } :
      kind === "text" ? { [empty ? "in" : "notIn"]: [null, ""] } : { [empty ? "equals" : "not"]: null };
  } else {
    if (text === "") return;
    const value = kind === "boolean" ? text === "true" :
      kind === "number" ? Number(text) : text;
    if (kind === "number" && !Number.isFinite(value)) return;
    predicate = { [operator]: value };
  }
  const condition = { [field.value]: predicate };
  return relation ? { [relation]: { [many === "1" ? "some" : "is"]: condition } } : condition;
}

function readFilter(root) {
  let count = 0;
  function groupFilter(group) {
    const rules = group.querySelector(":scope > [data-conditions]");
    const logic = group.querySelector(":scope > .grid-filter-heading [data-group-logic]")?.value ?? group.dataset.logic;
    const conditions = [...rules.children].flatMap((rule, index) => {
      const connector = rule.querySelector(":scope > .grid-filter-connector");
      const join = connector.querySelector("[data-join]");
      const label = connector.querySelector("[data-filter-join]");
      label.textContent = translate(root, index === 0 ? "Where" : logic === "AND" ? "and" : "or");
      join.hidden = index !== 1 || group.dataset.depth !== "0";
      label.hidden = !join.hidden;
      if (!join.hidden) join.value = logic;
      if (rule.hasAttribute("data-condition-group")) {
        return groupFilter(rule.querySelector(":scope > [data-filter-group]")) ?? [];
      }
      const condition = rule.dataset.clause ? JSON.parse(rule.dataset.clause) : comparison(rule);
      if (!condition) return [];
      count++;
      return condition;
    });
    return conditions.length ? { [logic]: conditions } : undefined;
  }
  return { where: root ? groupFilter(root) : undefined, count };
}

function readMetric(form) {
  const field = form.querySelector("[data-metric-field]")?.selectedOptions[0];
  if (!field) return {};
  const metric = form.querySelector("[data-metric]");
  for (const option of metric.options) {
    option.hidden = option.disabled =
      (["_sum", "_avg"].includes(option.value) && field.dataset.kind !== "number") ||
      (["_min", "_max"].includes(option.value) && !["number", "text", "date", "datetime"].includes(field.dataset.kind));
  }
  if (metric.selectedOptions[0].disabled) metric.value = "_count";
  metric.disabled = !field.value;
  markMenu(metric.closest("[data-menu]"), field.value ? 1 : 0);
  return field.value ? { [metric.value]: { [field.value]: true } } : {};
}

function refresh(grid, delay = 0) {
  const form = grid.querySelector("[data-grid-form]");
  clearTimeout(pending.get(grid));
  const send = () => {
    if (!grid.isConnected) return;
    const { where, count } = readFilter(form.querySelector("[data-filter-group]"));
    const sort = readOrder(form, "sort");
    const group = readOrder(form, "group");
    const totals = readMetric(form);
    const query = { where };
    markMenu(form.querySelector("[data-menu=filter]"), count);
    const sortTitle = form.querySelector("[data-menu=sort] .grid-panel-title");
    if (sortTitle) sortTitle.textContent = translate(form, group.length ? "Sort within groups by" : "Sort by");
    if (group.length) {
      query.by = group.map((term) => Object.keys(term)[0]);
      query.orderBy = group;
      query.take = 100;
    } else {
      query.take = 100;
      query.orderBy = sort;
    }
    grid.querySelector("[data-grid-error]").hidden = true;
    htmx.ajax("POST", grid.dataset.path, {
      source: form, target: grid.querySelector("#grid-results"), swap: "innerHTML",
      values: { q: JSON.stringify(query), totals: JSON.stringify(totals), row_sort: JSON.stringify(sort) },
    }).catch(() => {}); // HTMX reports errors through events and rejects replaced requests.
  };
  if (delay) pending.set(grid, setTimeout(send, delay));
  else send();
}

function loadGroup(button) {
  const grid = button.closest("[data-grid]");
  if (button.hasAttribute("data-loading-group")) return;
  grid.querySelector("[data-grid-error]").hidden = true;
  const queue = groupLoads.get(grid) ?? { active: 0, waiting: [] };
  groupLoads.set(grid, queue);
  button.setAttribute("data-loading-group", "");
  queue.waiting.push(button);
  function drain() {
    while (queue.active < 4 && queue.waiting.length) {
      const source = queue.waiting.shift();
      if (!source.isConnected || source.closest(".grid-group:not([open])")) {
        source.removeAttribute("data-loading-group");
        continue;
      }
      const target = source.closest("[data-group-rows]");
      queue.active++;
      htmx.ajax("POST", grid.dataset.path, { source, target, swap: "innerHTML",
        values: {
          q: target.dataset.groupRows, group_path: target.dataset.groupPath,
          row_offset: target.dataset.rowOffset, partial: "rows",
        },
      }).catch(() => {}).finally(() => {
        queue.active--;
        source.removeAttribute("data-loading-group");
        drain();
      });
    }
  }
  drain();
}

function setGroupVisibility(grid) {
  const open = grid.dataset.groupVisibility === "expand";
  for (const group of grid.querySelectorAll(".grid-group")) group.open = open;
}

document.addEventListener("toggle", (event) => {
  const menu = event.target;
  if (menu.matches("[data-menu=search]") && !menu.open) {
    const finder = finders.get(menu.closest("[data-grid]"));
    if (finder) {
      finder.input.value = "";
      finder.sync();
    }
  }
  if (menu.matches("[data-menu=sort], [data-menu=group]") && !menu.open) {
    togglePicker(menu, false, false);
  }
  if (!menu.open) return;
  if (menu.matches("[data-menu]")) {
    for (const other of menu.closest("[data-grid-form]").querySelectorAll("[data-menu]:not([data-menu=search])[open]")) {
      if (other !== menu) other.open = false;
    }
    const panel = menu.querySelector(".grid-panel");
    panel.style.removeProperty("--grid-panel-shift");
    const { left, right } = panel.getBoundingClientRect();
    const shift = Math.max(0, 8 - left) - Math.max(0, right - document.documentElement.clientWidth + 8);
    if (shift) panel.style.setProperty("--grid-panel-shift", shift + "px");
    panel.querySelector("[data-search], [data-field-search]")?.focus();
  } else if (menu.matches(".grid-group")) {
    for (const button of menu.querySelectorAll("[data-load-group]")) {
      if (!button.closest(".grid-group:not([open])")) loadGroup(button);
    }
  }
}, true);

document.addEventListener("click", (event) => {
  const path = event.composedPath();
  const picker = calendarOwner(path);
  for (const menu of document.querySelectorAll(".app-menu[open], [data-menu]:not([data-menu=search])[open]")) {
    if (!path.includes(menu) && !menu.contains(picker)) menu.open = false;
  }
  const button = event.target.closest("button");
  const grid = button?.closest("[data-grid]");
  if (!grid) return;
  const kind = button.dataset.add;
  if (button.hasAttribute("data-views-toggle")) {
    viewsOpen = !viewsOpen;
    syncViews(grid);
  } else if (button.hasAttribute("data-order-add")) {
    togglePicker(button.closest("[data-menu]"), button.getAttribute("aria-expanded") === "false");
  } else if (button.hasAttribute("data-order-choice")) {
    const menu = button.closest("[data-menu]");
    const item = addItem(grid, menu.dataset.menu, menu.querySelector("[data-order-rules]"));
    const field = item.querySelector("[data-order-field]");
    field.value = button.dataset.orderChoice;
    togglePicker(menu, false, false);
    field.focus();
    refresh(grid);
  } else if (button.hasAttribute("data-set-groups")) {
    grid.dataset.groupVisibility = button.dataset.setGroups;
    setGroupVisibility(grid);
  } else if (kind) {
    const group = button.closest("[data-filter-group]");
    const item = addItem(grid, kind, group.querySelector(":scope > [data-conditions]"));
    if (kind === "condition-group") {
      const child = item.querySelector("[data-filter-group]");
      child.dataset.depth = Number(group.dataset.depth) + 1;
      child.querySelector("[data-add=condition-group]").hidden = Number(child.dataset.depth) >= 2;
      item.querySelector("[data-add=condition]").click();
    } else {
      const field = item.querySelector("[data-field]");
      const available = new Set([...field.options].map((option) => option.value));
      const first = [...grid.querySelectorAll("[data-column-toggle]:checked")]
        .find((control) => available.has(control.dataset.columnToggle));
      if (first) field.value = first.dataset.columnToggle;
      filterInput(item);
      field.focus();
    }
    readFilter(grid.querySelector("[data-filter-group]"));
  } else if (button.hasAttribute("data-remove")) {
    const item = button.closest("[data-reorder-item]");
    const panel = button.closest(".grid-panel");
    item.remove();
    refresh(grid);
    panel.querySelector("[data-add]:not([hidden]), [data-order-add]:not([hidden])")?.focus();
  } else if (button.hasAttribute("data-column-pin")) {
    button.setAttribute("aria-pressed", String(button.getAttribute("aria-pressed") !== "true"));
    updateColumns(grid);
  } else if (button.dataset.fieldsAction) {
    for (const control of grid.querySelectorAll("[data-column-toggle]")) {
      control.checked = button.dataset.fieldsAction === "show";
    }
    updateColumns(grid);
    grid.querySelector("[data-field-search]").focus();
  } else if (button.hasAttribute("data-find-step")) {
    finders.get(grid)?.step(Number(button.dataset.findStep));
  } else if (button.hasAttribute("data-find-close")) {
    const menu = button.closest("[data-menu]");
    menu.open = false;
    menu.querySelector("summary").focus();
  } else if (button.hasAttribute("data-load-group")) {
    loadGroup(button);
  }
});

document.addEventListener("keydown", (event) => {
  const menu = event.target.closest(".app-menu[open], [data-menu][open]");
  if (menu && event.key === "Escape") {
    event.preventDefault();
    if (menu.querySelector("[data-order-picker]:not([hidden])")) {
      togglePicker(menu, false);
      return;
    }
    menu.open = false;
    menu.querySelector("summary").focus();
  } else if (menu && event.target.matches("[data-order-search]") && ["Enter", "ArrowDown"].includes(event.key)) {
    event.preventDefault();
    const first = menu.querySelector("[data-order-choice]:not([hidden])");
    if (event.key === "Enter") first?.click();
    else first?.focus();
  } else if (menu && event.key === "Enter" && event.target.matches("[data-search]") && !event.isComposing) {
    event.preventDefault();
    finders.get(menu.closest("[data-grid]"))?.step(event.shiftKey ? -1 : 1);
  }
});

document.addEventListener("input", (event) => {
  if (event.isComposing) return;
  const input = event.target;
  const grid = input.closest("[data-grid]");
  if (input.matches("[data-view-search]")) {
    const term = input.value.trim().toLowerCase();
    for (const link of grid.querySelectorAll("#grid-views nav a")) {
      link.hidden = !link.textContent.trim().toLowerCase().includes(term);
    }
    grid.querySelector("[data-no-views]").hidden = Boolean(grid.querySelector("#grid-views nav a:not([hidden])"));
  } else if (input.matches("[data-field-search]")) filterColumns(input);
  else if (input.matches("[data-order-search]")) updatePicker(input.closest("[data-menu]"));
  else if (input.matches("[data-value]")) refresh(grid, 250);
  else if (input.matches("[data-search]")) {
    const finder = finders.get(grid);
    clearTimeout(findTimers.get(grid));
    if (!input.value.trim()) finder.sync();
    else findTimers.set(grid, setTimeout(() => finder.sync(), 180));
  }
});

document.addEventListener("change", (event) => {
  const control = event.target;
  const form = control.closest("[data-grid-form]");
  if (!form || control.matches("[data-search], [data-field-search], [data-order-search], [data-value]")) return;
  const grid = form.closest("[data-grid]");
  if (control.matches("[data-column-toggle]")) {
    updateColumns(grid);
    return;
  }
  if (control.matches("[data-join]")) control.closest("[data-filter-group]").dataset.logic = control.value;
  if (control.matches("[data-field], [data-operator]")) filterInput(control.closest("[data-condition]"));
  refresh(grid);
});

document.addEventListener("submit", (event) => {
  const form = event.target.closest("[data-grid-form]");
  if (!form) return;
  event.preventDefault();
  if (!document.activeElement.matches("[data-search], [data-field-search], [data-order-search]")) {
    refresh(form.closest("[data-grid]"));
  }
});

document.addEventListener("htmx:afterSwap", (event) => {
  for (const grid of event.detail.elt.querySelectorAll("[data-grid]")) configure(grid);
  const grid = event.detail.elt.closest("[data-grid]");
  if (grid) {
    syncColumns(grid);
    if (grid.dataset.groupVisibility && event.detail.elt.matches("#grid-results")) setGroupVisibility(grid);
    finders.get(grid)?.sync();
  }
});
document.addEventListener("htmx:beforeCleanupElement", (event) => {
  finders.get(event.target)?.stop();
});
for (const grid of document.querySelectorAll("[data-grid]")) configure(grid);

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-inline-add], [data-inline-remove]");
  if (!button) return;
  const section = button.closest("[data-inline]");
  if (button.hasAttribute("data-inline-remove")) {
    button.closest("[data-inline-row]").remove();
    section.querySelector("[data-inline-add]").focus();
    return;
  }
  const row = section.querySelector("template").content.firstElementChild.cloneNode(true);
  section.querySelector("[data-inline-rows]").append(row);
  row.querySelector(".form-control, .form-select").focus();
});

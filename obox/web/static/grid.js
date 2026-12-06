const htmx = window.htmx;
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
    error.textContent = page.querySelector("[role=alert]")?.textContent ?? "Could not load records.";
    error.hidden = false;
  } else if (target?.id === "shell" && [401, 403, 404, 409, 422].includes(xhr.status)) {
    event.detail.shouldSwap = true;
  }
});

function syncColumns(grid) {
  for (const control of grid.querySelectorAll("[data-column-toggle]")) {
    for (const cell of grid.querySelectorAll("[data-column=" + CSS.escape(control.dataset.columnToggle) + "]")) {
      cell.hidden = !control.checked;
    }
  }
  for (const row of grid.querySelectorAll(".grid-row")) {
    for (const side of ["left", "right"]) {
      const pinned = [...row.querySelectorAll(".pin-" + side + ":not([hidden])")];
      if (side === "right") pinned.reverse();
      pinned.forEach((cell, index) => cell.style.setProperty("--pin-offset", (index * 11) + "rem"));
    }
  }
}

function configure(grid) {
  const query = JSON.parse(grid.dataset.query);
  const form = grid.querySelector("[data-grid-form]");
  const sorts = query.orderBy ?? [];
  const groups = query.by ?? [];
  [...form.querySelectorAll("[name=sort]")].forEach((select, index) => {
    const term = Object.entries(sorts[index] ?? {})[0];
    if (term) {
      select.value = term[0];
      form.querySelectorAll("[name=direction]")[index].value = term[1].sort ?? term[1];
    }
  });
  [...form.querySelectorAll("[name=group]")].forEach((select, index) => {
    select.value = groups[index] ?? "";
  });
}

function filter(group) {
  const conditions = [];
  for (const rule of group.querySelector(":scope > [data-conditions]").children) {
    if (rule.matches("[data-filter-group]")) {
      const nested = filter(rule);
      if (Object.keys(nested).length) conditions.push(nested);
      continue;
    }
    const field = rule.querySelector("[data-field]").selectedOptions[0];
    const operator = rule.querySelector("[data-operator]").value;
    const input = rule.querySelector("[data-value]");
    let value = input.value;
    if (operator === "null") value = null;
    if (field.dataset.kind === "number" && value !== null && value.trim() !== "") value = Number(value);
    if (field.dataset.kind === "boolean" && value !== null) value = value === "true";
    const comparison = { [field.value]: { [operator === "null" ? "equals" : operator]: value } };
    const relation = field.dataset.relation;
    const quantifier = field.dataset.many === "1" ? "some" : "is";
    conditions.push(relation ? { [relation]: { [quantifier]: comparison } } : comparison);
  }
  return conditions.length ? { [group.querySelector(":scope > label [data-logic]").value]: conditions } : {};
}

function filterInput(rule) {
  const field = rule.querySelector("[data-field]").selectedOptions[0];
  const operator = rule.querySelector("[data-operator]");
  const value = rule.querySelector("[data-value]");
  const kind = field.dataset.kind;
  for (const option of operator.options) {
    option.disabled = (["contains", "startsWith", "endsWith"].includes(option.value) && kind !== "text") ||
      (["lt", "gt"].includes(option.value) && kind === "boolean");
  }
  if (operator.selectedOptions[0].disabled) operator.value = "equals";
  value.type = kind === "number" ? "number" : "text";
  value.hidden = operator.value === "null";
  value.required = !value.hidden && kind === "number";
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  const grid = button?.closest("[data-grid]");
  if (!grid) return;
  if (button.dataset.add) {
    const group = button.closest("[data-filter-group]");
    const item = grid.querySelector("[data-" + button.dataset.add + "-template]")
      .content.firstElementChild.cloneNode(true);
    if (button.dataset.add === "group") {
      item.dataset.depth = Number(group.dataset.depth) + 1;
      item.querySelector("[data-add=group]").hidden = Number(item.dataset.depth) >= 2;
    } else {
      filterInput(item);
    }
    group.querySelector(":scope > [data-conditions]").append(item);
  } else if (button.hasAttribute("data-remove")) {
    button.closest("[data-condition], [data-filter-group]").remove();
  } else if (button.hasAttribute("data-load-group")) {
    const target = button.closest("[data-group-rows]");
    htmx.ajax("POST", grid.dataset.path, { target, swap: "innerHTML",
      values: { q: target.dataset.groupRows, partial: "rows" } });
  }
});

document.addEventListener("change", (event) => {
  const grid = event.target.closest("[data-grid]");
  if (grid && event.target.hasAttribute("data-column-toggle")) syncColumns(grid);
  const rule = event.target.closest("[data-condition]");
  if (rule && event.target.matches("[data-field], [data-operator]")) filterInput(rule);
});

document.addEventListener("submit", (event) => {
  const form = event.target.closest("[data-grid-form]");
  if (!form) return;
  event.preventDefault();
  const grid = form.closest("[data-grid]");
  for (const menu of form.querySelectorAll("details[open]")) menu.open = false;
  grid.querySelector("[data-grid-error]").hidden = true;
  const data = new FormData(form);
  const query = {};
  const group = form.querySelector("[data-filter-group]");
  if (group) query.where = filter(group);
  const search = data.get("search")?.trim();
  if (search) query.search = { query: search, fields: data.getAll("search-fields"), mode: "insensitive" };
  const dimensions = [...new Set(data.getAll("group").filter(Boolean))];
  const metric = data.get("metric");
  const field = data.get("metric-field");
  const metrics = field ? { [metric]: { [field]: true } } : {};
  if (dimensions.length) {
    query.by = dimensions;
    Object.assign(query, metrics);
  } else {
    const directions = data.getAll("direction");
    query.take = 100;
    query.orderBy = data.getAll("sort").flatMap((sort, index) => sort ? [{ [sort]: directions[index] }] : []);
  }
  htmx.ajax("POST", grid.dataset.path, {
    target: grid.querySelector("#grid-results"), swap: "innerHTML",
    values: { q: JSON.stringify(query), totals: JSON.stringify(metrics) },
  });
});

document.addEventListener("htmx:afterSwap", (event) => {
  const grids = event.detail.elt.querySelectorAll("[data-grid]");
  for (const grid of grids) {
    configure(grid);
    syncColumns(grid);
  }
  const parent = event.detail.elt.closest("[data-grid]");
  if (parent) syncColumns(parent);
});
for (const grid of document.querySelectorAll("[data-grid]")) {
  configure(grid);
  syncColumns(grid);
}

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

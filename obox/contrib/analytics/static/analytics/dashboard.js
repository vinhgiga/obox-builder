const charts = new WeakMap();
const modalCharts = new WeakMap();
const modalStates = new WeakMap();
const pending = new WeakSet();
const loadedPanels = new WeakSet();
const colors = ["#206bc4", "#2b8a6e", "#9051b8", "#c45b24", "#28788e", "#a7466a"];
let library;

function createChart(canvas, config, onClick) {
  const donut = config.type === "doughnut";
  const datasets = config.datasets.map((series, index) => ({
    ...series,
    backgroundColor: series.backgroundColor ?? (donut ? config.labels.map((_, i) => colors[i % colors.length]) : colors[index % colors.length]),
  }));
  return new globalThis.Chart(canvas, {
    type: config.type,
    data: { labels: config.labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: matchMedia("(prefers-reduced-motion: reduce)").matches ? false : { duration: 300 },
      interaction: { mode: "nearest", intersect: true },
      plugins: { legend: { display: donut || datasets.length > 1 } },
      scales: donut ? undefined : { x: { stacked: config.stacked }, y: { stacked: config.stacked } },
      onHover: (_event, marks) => { canvas.style.cursor = marks.length ? "pointer" : ""; },
      onClick: (_event, marks) => onClick(marks[0]),
    },
  });
}

function panelLink(panel, mark) {
  if (!mark) return;
  return panel.querySelector(`[data-mark="${mark.index}-${mark.datasetIndex}"]`);
}

function destroyModal(dialog) {
  modalCharts.get(dialog)?.destroy();
  modalCharts.delete(dialog);
  const state = modalStates.get(dialog);
  if (state) state.request++;
}

async function openModal(panel, selectedIndex = 0) {
  const dialog = panel.closest("[data-dashboard]")?.querySelector("[data-dashboard-modal]");
  const source = panel.querySelector("[data-dashboard-chart]");
  if (!dialog || !source) return;

  const state = {
    config: JSON.parse(source.dataset.dashboardChart),
    tabs: JSON.parse(source.dataset.dashboardTabs || "[]"),
    request: 0,
  };
  modalStates.set(dialog, state);
  dialog.querySelector("#dashboard-modal-title").textContent = panel.querySelector("h2")?.textContent ?? "";
  const toolbar = dialog.querySelector("[data-dashboard-toolbar]");
  const tabList = dialog.querySelector("[data-dashboard-tabs]");
  toolbar.append(tabList);
  tabList.replaceChildren(...state.tabs.map((tab, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.id = `dashboard-modal-tab-${index}`;
    button.setAttribute("role", "tab");
    button.setAttribute("aria-selected", "false");
    button.setAttribute("aria-controls", "dashboard-modal-data");
    button.dataset.dashboardTab = String(index);
    button.dataset.url = tab.url;
    button.tabIndex = -1;
    button.textContent = tab.label;
    return button;
  }));
  tabList.hidden = !state.tabs.length;
  toolbar.hidden = !state.tabs.length;

  const data = dialog.querySelector("[data-dashboard-data]");
  data.replaceChildren();
  if (!state.tabs.length) {
    const empty = document.createElement("p");
    empty.className = "text-secondary";
    empty.textContent = dialog.dataset.empty;
    data.append(empty);
    data.removeAttribute("aria-labelledby");
  }

  if (!dialog.open) dialog.showModal();
  modalCharts.get(dialog)?.destroy();
  modalCharts.delete(dialog);
  dialog.querySelector(".dashboard-modal-plot").hidden = false;
  try {
    library ??= import("./vendor/chart.js/chart.umd.min.js").catch((error) => {
      library = undefined;
      throw error;
    });
    await library;
    if (!dialog.open || modalStates.get(dialog) !== state) return;
    modalCharts.set(dialog, createChart(
      dialog.querySelector("[data-dashboard-modal-chart]"),
      state.config,
      (mark) => { if (mark) selectTab(dialog, mark.index); },
    ));
  } catch {
    dialog.querySelector(".dashboard-modal-plot").hidden = true;
  }
  if (state.tabs.length) selectTab(dialog, selectedIndex);
}

async function selectTab(dialog, index) {
  const state = modalStates.get(dialog);
  if (!state?.tabs.length) return;
  const selected = Math.max(0, Math.min(index, state.tabs.length - 1));
  const toolbar = dialog.querySelector("[data-dashboard-toolbar]");
  const tabList = dialog.querySelector("[data-dashboard-tabs]");
  toolbar.append(tabList);
  toolbar.hidden = false;
  const buttons = [...tabList.querySelectorAll("[role=tab]")];
  for (const [position, button] of buttons.entries()) {
    const active = position === selected;
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
  }

  const data = dialog.querySelector("[data-dashboard-data]");
  data.setAttribute("aria-labelledby", buttons[selected].id);
  const loading = document.createElement("p");
  loading.className = "text-secondary";
  loading.textContent = dialog.dataset.loading;
  data.replaceChildren(loading);
  const request = ++state.request;
  try {
    const response = await fetch(buttons[selected].dataset.url, {
      credentials: "same-origin",
      headers: { "HX-Request": "true" },
    });
    if (!response.ok) throw new Error("Request failed");
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    const grid = page.querySelector(".grid-workspace");
    if (!grid) throw new Error("Grid not found");
    if (modalStates.get(dialog) !== state || state.request !== request) return;
    grid.classList.add("dashboard-modal-grid");
    const form = grid.querySelector("[data-grid-form]");
    form.insertBefore(tabList, form.querySelector(".grid-tools"));
    toolbar.hidden = true;
    data.replaceChildren(grid);
    window.htmx.process(data);
    document.dispatchEvent(new CustomEvent("htmx:afterSwap", { detail: { elt: data } }));
  } catch {
    if (modalStates.get(dialog) !== state || state.request !== request) return;
    const error = document.createElement("p");
    error.className = "text-secondary";
    error.textContent = dialog.dataset.loadError;
    data.replaceChildren(error);
  }
}

async function mountChart(canvas) {
  if (pending.has(canvas)) return;
  pending.add(canvas);
  const panel = canvas.closest("[data-dashboard-panel]");
  const plot = canvas.parentElement;
  const table = panel.querySelector("details");
  const config = JSON.parse(canvas.dataset.dashboardChart);
  try {
    library ??= import("./vendor/chart.js/chart.umd.min.js").catch((error) => {
      library = undefined;
      throw error;
    });
    await library;
    if (!canvas.isConnected) return;
    plot.hidden = false;
    charts.set(canvas, createChart(canvas, config, (mark) => {
      if (mark) openModal(panel, mark.index).catch(() => panelLink(panel, mark)?.click());
    }));
    if (table) table.open = false;
  } catch {
    plot.hidden = true;
  }
}

function mount(root) {
  root.querySelectorAll("[data-dashboard-chart]").forEach(mountChart);
}

function loadPanels(root) {
  for (const panel of root.querySelectorAll("[data-dashboard-panel]")) {
    if (loadedPanels.has(panel)) continue;
    loadedPanels.add(panel);
    window.htmx.process(panel);
    window.htmx.trigger(panel, "dashboard:load");
  }
}

document.addEventListener("htmx:load", (event) => loadPanels(event.detail.elt));
document.addEventListener("htmx:afterSwap", (event) => mount(event.detail.elt));
document.addEventListener("htmx:beforeCleanupElement", (event) => charts.get(event.detail.elt)?.destroy());
document.addEventListener("htmx:beforeCleanupElement", (event) => {
  const element = event.detail.elt;
  const modal = element.matches?.("[data-dashboard-modal]")
    ? element
    : element.querySelector?.("[data-dashboard-modal]");
  if (modal) destroyModal(modal);
});
document.addEventListener("htmx:beforeSwap", (event) => {
  const { target, xhr } = event.detail;
  if (target.matches("[data-dashboard-panel]") && xhr.getResponseHeader("X-Obox-Panel-Error")) {
    event.detail.shouldSwap = true;
  }
});
for (const type of ["htmx:sendError", "htmx:timeout", "htmx:responseError"]) {
  document.addEventListener(type, (event) => {
    const panel = event.detail.elt;
    if (!panel?.matches("[data-dashboard-panel]") || !panel.isConnected
        || event.detail.xhr.getResponseHeader("X-Obox-Panel-Error")) return;
    const fallback = panel.closest("[data-dashboard]").querySelector("[data-dashboard-network-error]");
    const heading = panel.querySelector("h2");
    const card = fallback.content.firstElementChild.cloneNode(true);
    if (heading) card.prepend(heading);
    panel.replaceChildren(card);
  });
}

document.addEventListener("click", (event) => {
  const opener = event.target.closest("[data-dashboard-open]");
  if (opener) {
    openModal(opener.closest("[data-dashboard-panel]")).catch(() => {});
    return;
  }
  const tab = event.target.closest("[data-dashboard-tab]");
  if (tab) {
    selectTab(tab.closest("[data-dashboard-modal]"), Number(tab.dataset.dashboardTab));
    return;
  }
  if (event.target.closest("[data-dashboard-close]")) {
    event.target.closest("[data-dashboard-modal]").close();
  }
});

document.addEventListener("keydown", (event) => {
  const tab = event.target.closest("[data-dashboard-tab]");
  if (!tab || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  const buttons = [...tab.closest("[data-dashboard-tabs]").querySelectorAll("[role=tab]")];
  const index = buttons.indexOf(tab);
  const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1
    : (index + (event.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length;
  event.preventDefault();
  buttons[next].focus();
  selectTab(tab.closest("[data-dashboard-modal]"), next);
});

document.addEventListener("close", (event) => {
  if (!event.target.matches("[data-dashboard-modal]")) return;
  destroyModal(event.target);
}, true);

document.addEventListener("click", (event) => {
  if (event.target.matches("[data-dashboard-modal]")) event.target.close();
  const retry = event.target.closest("[data-dashboard-retry]");
  if (!retry) return;
  retry.disabled = true;
  window.htmx.trigger(retry.closest("[data-dashboard-panel]"), "dashboard:retry");
});

mount(document);
loadPanels(document);

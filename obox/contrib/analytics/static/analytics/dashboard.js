const charts = new WeakMap();
const pending = new WeakSet();
const loadedPanels = new WeakSet();
const colors = ["#206bc4", "#2b8a6e", "#9051b8", "#c45b24", "#28788e", "#a7466a"];
let library;

async function mountChart(canvas) {
  if (pending.has(canvas)) return;
  pending.add(canvas);
  const panel = canvas.closest("[data-dashboard-panel]");
  const plot = canvas.parentElement;
  const table = panel.querySelector("details");
  const config = JSON.parse(canvas.dataset.dashboardChart);
  const donut = config.type === "doughnut";
  const link = (mark) => mark && panel.querySelector(`[data-mark="${mark.index}-${mark.datasetIndex}"]`);
  try {
    library ??= import("./vendor/chart.js/chart.umd.min.js").catch((error) => {
      library = undefined;
      throw error;
    });
    await library;
    if (!canvas.isConnected) return;
    const datasets = config.datasets.map((series, index) => ({
      ...series,
      backgroundColor: series.backgroundColor ?? (donut ? config.labels.map((_, i) => colors[i % colors.length]) : colors[index % colors.length]),
    }));
    plot.hidden = false;
    const chart = new globalThis.Chart(canvas, {
      type: config.type,
      data: { labels: config.labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: matchMedia("(prefers-reduced-motion: reduce)").matches ? false : { duration: 300 },
        interaction: { mode: "nearest", intersect: true },
        plugins: { legend: { display: donut || datasets.length > 1 } },
        scales: donut ? undefined : { x: { stacked: config.stacked }, y: { stacked: config.stacked } },
        onHover: (_event, marks) => { canvas.style.cursor = link(marks[0]) ? "pointer" : ""; },
        onClick: (_event, marks) => { link(marks[0])?.click(); },
      },
    });
    charts.set(canvas, chart);
    table.open = false;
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
  const retry = event.target.closest("[data-dashboard-retry]");
  if (!retry) return;
  retry.disabled = true;
  window.htmx.trigger(retry.closest("[data-dashboard-panel]"), "dashboard:retry");
});
mount(document);
loadPanels(document);

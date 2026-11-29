const overscan = 6;
const preloadRows = 4;
const focusable = 'a[href], button:not([disabled]), [tabindex="0"]';

function virtualizeGrid(table) {
  const scroll = table.closest(".grid-record-scroll");
  const header = table.tHead;
  const body = table.tBodies[0];
  if (!scroll || !header || !body?.querySelector("[data-grid-row]")) return;

  const next = document.querySelector("a[data-grid-next]");
  const feedback = document.querySelector("[data-grid-load]");
  const status = feedback?.querySelector('[role="status"]');
  const retry = feedback?.querySelector("button");
  const template = document.createElement("template");
  const rows = [];
  const visible = [];
  const rowByNode = new WeakMap();
  const groupPath = [];
  let collapsedDepth = 0;
  let expandNewGroups = true;
  let page = Number(table.dataset.virtualGrid);
  let loading = false;
  let failed = false;
  let paused = false;
  let frame = 0;
  let range = "";

  const rootFontSize = () => Number.parseFloat(getComputedStyle(document.documentElement).fontSize);
  const columnWidths = [...header.rows[0].cells].map((cell) => cell.getBoundingClientRect().width);
  const columns = document.createElement("colgroup");
  const rem = rootFontSize();
  for (const width of columnWidths) {
    const column = document.createElement("col");
    column.style.width = `${width / rem}rem`;
    columns.append(column);
  }
  table.prepend(columns);
  table.style.width = `${columnWidths.reduce((width, value) => width + value, 0) / rem}rem`;
  scroll.classList.add("grid-virtualized");

  function updateVisibility(row) {
    if (row.depth && row.depth <= collapsedDepth) collapsedDepth = 0;
    row.index = -1;
    if (collapsedDepth) return;
    row.index = visible.length;
    visible.push(row);
    if (row.depth && !row.expanded) collapsedDepth = row.depth;
  }

  function appendRows(elements, initial = false) {
    let atBoundary = !initial;
    for (const element of elements) {
      const depth = Number(element.dataset.groupDepth) || 0;
      if (depth) {
        const key = element.dataset.groupKey;
        // A standalone paginated view repeats the open groups on its first record.
        if (atBoundary && key && groupPath[depth - 1] === key) continue;
        groupPath.length = depth;
        groupPath[depth - 1] = key;
      } else {
        atBoundary = false;
      }
      const row = {
        depth,
        markup: element.outerHTML,
        focusable: Boolean(element.querySelector(focusable)),
        expanded: expandNewGroups,
        node: initial ? element : null,
      };
      if (initial) rowByNode.set(element, row);
      rows.push(row);
      updateVisibility(row);
    }
    range = "";
  }

  function recordNode(row) {
    if (!row.node) {
      template.innerHTML = row.markup;
      row.node = template.content.firstElementChild;
      rowByNode.set(row.node, row);
    }
    if (row.depth) {
      const toggle = row.node.querySelector("[data-group-toggle]");
      const expanded = String(row.expanded);
      if (toggle.getAttribute("aria-expanded") !== expanded) {
        toggle.setAttribute("aria-expanded", expanded);
        toggle.querySelector(".group-caret").textContent = row.expanded ? "▾" : "▸";
      }
    }
    return row.node;
  }

  function spacer(height) {
    const node = document.createElement("tr");
    node.className = "grid-spacer";
    node.setAttribute("aria-hidden", "true");
    const cell = node.insertCell();
    cell.colSpan = columnWidths.length;
    cell.style.height = `${height}px`;
    return node;
  }

  function render() {
    const rowHeight = 2 * rootFontSize();
    const viewport = Math.max(0, scroll.clientHeight - header.offsetHeight);
    const offset = Math.max(0, scroll.scrollTop);
    const start = Math.min(visible.length, Math.max(0, Math.floor(offset / rowHeight) - overscan));
    const end = Math.min(visible.length, Math.ceil((offset + viewport) / rowHeight) + overscan);
    const focused = rowByNode.get(document.activeElement?.closest("tr"))?.index ?? -1;
    const key = `${start}:${end}:${focused}:${rowHeight}`;
    if (key !== range) {
      range = key;
      const indices = [];
      if (focused >= 0 && focused < start) indices.push(focused);
      for (let index = start; index < end; index += 1) indices.push(index);
      if (focused >= end) indices.push(focused);

      const nodes = [];
      let previous = 0;
      for (const index of indices) {
        if (index > previous) nodes.push(spacer((index - previous) * rowHeight));
        nodes.push(recordNode(visible[index]));
        previous = index + 1;
      }
      if (previous < visible.length) nodes.push(spacer((visible.length - previous) * rowHeight));

      const wanted = new Set(nodes);
      for (const node of [...body.rows]) {
        if (wanted.has(node)) continue;
        const row = rowByNode.get(node);
        if (row) row.node = null;
        node.remove();
      }
      let cursor = body.firstElementChild;
      for (const node of nodes) {
        if (node === cursor) cursor = cursor.nextElementSibling;
        else body.insertBefore(node, cursor);
      }
    }
    if (
      !paused &&
      !failed &&
      viewport &&
      visible.length * rowHeight - offset - viewport <= preloadRows * rowHeight
    ) {
      void loadNext();
    }
  }

  function scheduleRender() {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      render();
    });
  }

  async function loadNext() {
    if (!next || next.hidden || loading) return;
    loading = true;
    failed = false;
    status.textContent = status.dataset.gridLoading;
    retry.hidden = true;
    try {
      const url = new URL(next.href);
      url.searchParams.set("grid_rows", "1");
      const response = await fetch(url, {
        mode: "same-origin",
        redirect: "error",
        signal: AbortSignal.timeout(15_000),
      });
      if (!response.ok) throw new Error("Grid page request failed");
      template.innerHTML = await response.text();
      const fragment = template.content.querySelector("table[data-grid-page]");
      if (Number(fragment?.dataset.gridPage) !== page + 1 || !fragment.tBodies[0]?.rows.length) {
        throw new Error("Unexpected grid page");
      }
      const previousLength = visible.length;
      appendRows(fragment.tBodies[0].rows);
      template.innerHTML = "";
      page += 1;
      paused = visible.length === previousLength;
      const total = Number(fragment.dataset.gridTotal);
      const count = feedback.closest(".grid-status").querySelector(".grid-footer-count-number");
      const countLabel = count.nextElementSibling;
      count.textContent = String(total);
      countLabel.textContent = total === 1 ? "record" : "records";
      count.parentElement.setAttribute("aria-label", `${total} ${countLabel.textContent}`);
      if (table.hasAttribute("aria-rowcount"))
        table.setAttribute("aria-rowcount", String(total + 1));
      if (fragment.dataset.gridNext) next.href = fragment.dataset.gridNext;
      else {
        if (document.activeElement === next) scroll.focus({ preventScroll: true });
        next.hidden = true;
      }
      status.textContent = "";
      scheduleRender();
    } catch {
      failed = true;
      status.textContent = status.dataset.gridLoadError;
      retry.hidden = false;
    } finally {
      loading = false;
    }
  }

  function refreshGroups() {
    collapsedDepth = 0;
    visible.length = 0;
    for (const row of rows) updateVisibility(row);
    paused = false;
    range = "";
    render();
  }

  body.addEventListener("click", (event) => {
    const button = event.target.closest("[data-group-toggle]");
    const row = button && rowByNode.get(button.closest("tr"));
    if (!row) return;
    row.expanded = !row.expanded;
    refreshGroups();
  });
  for (const action of ["expand", "collapse"]) {
    document.querySelector(`[data-group-${action}-all]`)?.addEventListener("click", () => {
      expandNewGroups = action === "expand";
      for (const row of rows) row.expanded = expandNewGroups;
      refreshGroups();
    });
  }

  body.addEventListener("keydown", (event) => {
    if (event.key !== "Tab") return;
    const row = rowByNode.get(event.target.closest("tr"));
    if (!row) return;
    const links = [...row.node.querySelectorAll(focusable)];
    if (event.target !== (event.shiftKey ? links[0] : links.at(-1))) return;
    const step = event.shiftKey ? -1 : 1;
    for (let index = row.index + step; index >= 0 && index < visible.length; index += step) {
      const target = visible[index];
      if (!target.focusable) continue;
      if (target.node) return;
      event.preventDefault();
      scroll.scrollTop = index * 2 * rootFontSize();
      render();
      const targets = target.node.querySelectorAll(focusable);
      targets[event.shiftKey ? targets.length - 1 : 0].focus();
      return;
    }
  });

  retry?.addEventListener("click", () => {
    next?.focus({ preventScroll: true });
    void loadNext();
  });
  body.addEventListener("focusout", scheduleRender);
  scroll.addEventListener("scroll", scheduleRender, { passive: true });
  new ResizeObserver(scheduleRender).observe(scroll);
  appendRows([...body.rows], true);
  render();
}

const table = document.querySelector("table[data-virtual-grid]");
if (table) virtualizeGrid(table);

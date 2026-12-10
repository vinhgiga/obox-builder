function fold(value) {
  return value.normalize("NFC").toLowerCase();
}

const textHighlights = CSS.highlights && new Highlight();
const graphemes = textHighlights && new Intl.Segmenter();
const number = new Intl.NumberFormat(document.documentElement.lang || undefined);
if (textHighlights) CSS.highlights.set("obox-grid-find-text", textHighlights);

function textMatches(cell, needle) {
  const text = cell.textContent;
  const normalized = text.normalize("NFC");
  const folded = normalized.toLowerCase();
  const offsets = [];
  if (normalized !== text || folded.length !== text.length) {
    for (const { segment, index } of graphemes.segment(text)) {
      const end = index + segment.length;
      for (let i = 0; i < fold(segment).length; i++) offsets.push({ start: index, end });
    }
  }

  const nodes = [];
  const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
  let position = 0;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    nodes.push({ node, position });
    position += node.length;
  }
  const ranges = [];
  for (let index = folded.indexOf(needle); index !== -1; index = folded.indexOf(needle, index + needle.length)) {
    const start = offsets[index]?.start ?? index;
    const end = offsets[index + needle.length - 1]?.end ?? index + needle.length;
    const first = nodes.findLast(({ position }) => position <= start);
    const last = nodes.findLast(({ position }) => position <= end);
    const range = document.createRange();
    range.setStart(first.node, start - first.position);
    range.setEnd(last.node, end - last.position);
    ranges.push(range);
  }
  return ranges;
}

function nextPage(fragment, selector) {
  const next = fragment.querySelector(selector);
  return next && JSON.parse(next.getAttribute("hx-vals"));
}

function initialPage(grid) {
  const page = JSON.parse(grid.querySelector("[data-view]").dataset.view);
  const query = JSON.parse(page.q);
  delete query.skip;
  query.take ??= 20;
  return { ...page, q: JSON.stringify(query) };
}

async function readPage(grid, values, signal) {
  const response = await fetch(grid.dataset.path, {
    method: "POST", headers: { "HX-Request": "true" }, body: new URLSearchParams(values), signal,
  });
  if (!response.ok || response.redirected) throw new Error("Could not load records.");
  return new DOMParser().parseFromString(await response.text(), "text/html").body;
}

async function scanRows(grid, page, signal, groupPage) {
  const rows = [];
  for (let values = page; values; ) {
    const fragment = await readPage(grid, { ...values, partial: "rows" }, signal);
    for (const row of fragment.querySelectorAll("[data-grid-row]")) {
      const cells = new Map([...row.children].filter((cell) => cell.hasAttribute("data-column"))
        .map((cell) => [cell.dataset.column, fold(cell.textContent.trim())]));
      rows.push({ id: row.dataset.gridRow, cells, page: values, groupPage });
    }
    values = nextPage(fragment, "[data-next-rows]");
  }
  return rows;
}

async function scanView(grid, page, signal) {
  if (!JSON.parse(page.q).by) return scanRows(grid, page, signal);
  const rows = [];
  for (let values = page; values; ) {
    const fragment = await readPage(grid, values, signal);
    const groups = [...fragment.querySelectorAll("[data-group-rows]")];
    for (let start = 0; start < groups.length; start += 4) {
      const results = await Promise.all(groups.slice(start, start + 4).map((group) => scanRows(
        grid, {
          q: group.dataset.groupRows, group_path: group.dataset.groupPath, row_offset: group.dataset.rowOffset,
        }, signal, values,
      )));
      for (const result of results) rows.push(...result);
    }
    values = nextPage(fragment, "[data-next-groups]");
  }
  return rows;
}

export class GridFind {
  constructor(grid, syncColumns, translate = (message) => message) {
    this.grid = grid;
    this.syncColumns = syncColumns;
    this.translate = translate;
    this.menu = grid.querySelector("[data-menu=search]");
    this.input = this.menu.querySelector("[data-search]");
    this.count = this.menu.querySelector("[data-find-count]");
    this.buttons = this.menu.querySelectorAll("[data-find-step]");
    this.matches = [];
    this.byRow = new Map();
    this.textRanges = [];
  }

  clearTextHighlights() {
    for (const range of this.textRanges) textHighlights.delete(range);
    this.textRanges.length = 0;
  }

  stop() {
    this.scan?.controller.abort();
    this.jump?.abort();
    this.scan = null;
    this.clearTextHighlights();
  }

  sync() {
    const needle = this.menu.open ? fold(this.input.value.trim()) : "";
    this.needle = needle;
    this.menu.classList.toggle("is-active", Boolean(needle));
    if (!needle) {
      this.jump?.abort();
      if (!this.menu.open) this.stop();
      this.matches = [];
      this.byRow.clear();
      this.signature = "";
      if (this.count.textContent) this.paint("");
      return;
    }

    const page = initialPage(this.grid);
    const key = JSON.stringify(page);
    if (this.scan?.key !== key) {
      this.stop();
      this.matches = [];
      this.byRow.clear();
      this.signature = "";
      const scan = { key, controller: new AbortController() };
      this.scan = scan;
      scanView(this.grid, page, scan.controller.signal).then((rows) => {
        if (this.scan !== scan || !this.grid.isConnected) return;
        scan.rows = rows;
        this.sync();
      }).catch(() => {
        if (this.scan !== scan) return;
        scan.failed = true;
        this.sync();
      });
    }
    if (!this.scan.rows) {
      this.paint(this.translate(this.scan.failed ? "Search unavailable" : "Finding…"));
      return;
    }

    const columns = [...this.grid.querySelectorAll(".grid-head > [data-column]:not([hidden])")]
      .map((cell) => cell.dataset.column);
    const signature = JSON.stringify([needle, columns]);
    if (this.signature !== signature) {
      this.signature = signature;
      this.matches = [];
      this.byRow.clear();
      for (const row of this.scan.rows) {
        const matches = columns.filter((column) => row.cells.get(column)?.includes(needle));
        if (!matches.length) continue;
        this.byRow.set(row.id, new Set(matches));
        for (const column of matches) this.matches.push({ row, column });
      }
      this.index = 0;
      this.reveal();
    }
    this.paint();
  }

  paint(message) {
    const current = this.matches[this.index];
    this.count.textContent = message ?? (current
      ? `${number.format(this.index + 1)}/${number.format(this.matches.length)}` : "0/0");
    for (const button of this.buttons) button.disabled = this.matches.length < 2;
    this.clearTextHighlights();
    for (const row of this.grid.querySelectorAll("[data-grid-row]")) {
      const id = row.dataset.gridRow;
      const matches = this.byRow.get(id);
      for (const cell of row.children) {
        const column = cell.dataset.column;
        const hit = Boolean(matches?.has(column));
        cell.classList.toggle("grid-find-hit", hit);
        cell.classList.toggle("grid-find-current", current?.row.id === id && current?.column === column);
        if (hit && textHighlights) {
          for (const range of textMatches(cell, this.needle)) {
            textHighlights.add(range);
            this.textRanges.push(range);
          }
        }
      }
    }
  }

  step(direction) {
    const total = this.matches.length;
    if (!total) return;
    this.index = (this.index + direction + total) % total;
    this.reveal();
    this.paint();
  }

  async reveal() {
    this.jump?.abort();
    const match = this.matches[this.index];
    if (!match) return;
    const { row, column } = match;
    const selector = `[data-grid-row="${CSS.escape(row.id)}"] [data-column="${CSS.escape(column)}"]`;
    const jump = new AbortController();
    this.jump = jump;
    const signal = jump.signal;
    try {
      let cell = this.grid.querySelector(selector);
      if (!cell) {
        let target = this.grid.querySelector("#grid-results");
        if (row.groupPage) {
          const group = `[data-group-path="${CSS.escape(row.page.group_path)}"]`;
          if (!target.querySelector(group)) {
            const fragment = await readPage(this.grid, row.groupPage, signal);
            if (signal.aborted || !target.isConnected) return;
            target.replaceChildren(...fragment.childNodes);
            window.htmx.process(target);
          }
          target = target.querySelector(group);
          if (!target) throw new Error("Group unavailable.");
        }
        const values = row.groupPage ? { ...row.page, partial: "group-window" } : {
          ...initialPage(this.grid), q: row.page.q,
        };
        const fragment = await readPage(this.grid, values, signal);
        if (signal.aborted || !target.isConnected) return;
        for (const button of target.querySelectorAll(".htmx-request")) window.htmx.trigger(button, "htmx:abort");
        target.replaceChildren(...fragment.childNodes);
        window.htmx.process(target);
        this.syncColumns(this.grid);
        this.paint();
        cell = target.querySelector(selector);
      }
      if (!cell) return;
      for (let group = cell.closest(".grid-group"); group; group = group.parentElement.closest(".grid-group")) {
        group.open = true;
      }
      cell.scrollIntoView({ block: "nearest", inline: "nearest" });
    } catch {
      if (!signal.aborted && this.grid.isConnected) this.paint(this.translate("Match unavailable"));
    }
  }
}

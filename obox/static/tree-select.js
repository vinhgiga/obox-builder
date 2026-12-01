const messages = document.getElementById("obox-tree-select-script").dataset;

function normalize(text) {
  return text.normalize("NFD").replace(/\p{M}/gu, "").toLocaleLowerCase().replaceAll("đ", "d");
}

function mount(field, index) {
  const control = field.querySelector("[data-tree-control]");
  const panel = field.querySelector("[data-tree-panel]");
  if (typeof panel.showPopover !== "function") return;

  const trigger = control.querySelector("button");
  const placeholder = control.querySelector("[data-tree-placeholder]");
  const chips = control.querySelector("[data-tree-chips]");
  const search = panel.querySelector("[data-tree-search]");
  const empty = panel.querySelector("[data-tree-empty]");
  const expandAll = field.hasAttribute("data-expand-all");
  const anchor = `--obox-tree-select-${index}`;
  control.style.anchorName = anchor;
  panel.style.positionAnchor = anchor;
  panel.setAttribute("popover", "auto");
  placeholder.textContent ||= messages.placeholder;
  search.placeholder = messages.search;
  search.setAttribute("aria-label", messages.search);
  search.autofocus = true;
  search.hidden = false;
  empty.textContent = messages.empty;

  const groups = [];
  function readOptions(list, path = "") {
    const options = [];
    for (const row of list.children) {
      const label = row.querySelector("[data-tree-label]").textContent;
      if (row.hasAttribute("data-tree-group")) {
        const children = row.querySelector(":scope > ul");
        const toggle = row.querySelector("[data-tree-toggle]");
        const checkbox = row.querySelector("[data-tree-all]");
        const descendants = readOptions(children, `${path} ${normalize(label)}`);
        groups.push({ row, children, toggle, checkbox, descendants, expanded: expandAll });
        options.push(...descendants);
      } else {
        const input = row.querySelector("input");
        options.push({ row, input, label, keywords: `${path} ${normalize(label)}` });
      }
    }
    return options;
  }

  const options = readOptions(panel.querySelector(".obox-tree-options"));
  const groupByCheckbox = new Map(groups.map((group) => [group.checkbox, group]));
  const matchingEnabled = (group) =>
    group.descendants.filter(({ row, input }) => !row.hidden && !input.matches(":disabled"));

  function setExpanded(group, expanded) {
    group.toggle.setAttribute("aria-expanded", String(expanded));
    group.children.hidden = !expanded;
  }

  function updateGroups() {
    for (const group of groups) {
      const enabled = matchingEnabled(group);
      const checked = enabled.filter(({ input }) => input.checked).length;
      group.checkbox.disabled = enabled.length === 0;
      group.checkbox.checked = checked > 0 && checked === enabled.length;
      group.checkbox.indeterminate = checked > 0 && checked < enabled.length;
    }
  }

  function updateChips() {
    const selected = options.filter(({ input }) => input.checked);
    const buttons = selected.map(({ input, label }) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "obox-tree-chip";
      button.setAttribute("aria-label", `${messages.remove}: ${label}`);
      const text = document.createElement("span");
      text.textContent = label;
      const cross = document.createElement("span");
      cross.setAttribute("aria-hidden", "true");
      cross.textContent = "×";
      button.append(text, cross);
      button.disabled = input.disabled;
      button.addEventListener("click", () => {
        const position = [...chips.children].indexOf(button);
        input.checked = false;
        input.dispatchEvent(new Event("change", { bubbles: true }));
        const next = chips.children[position] ?? chips.lastElementChild;
        (next && !next.matches(":disabled") ? next : trigger).focus();
      });
      return button;
    });
    chips.replaceChildren(...buttons);
    placeholder.hidden = selected.length > 0;
  }

  function filter() {
    const terms = normalize(search.value).trim().split(/\s+/);
    for (const { row, keywords } of options) {
      row.hidden = !terms.every((term) => keywords.includes(term));
    }
    for (const group of groups) {
      group.row.hidden = group.descendants.every(({ row }) => row.hidden);
      setExpanded(group, Boolean(search.value.trim()) || group.expanded);
    }
    empty.hidden = options.some(({ row }) => !row.hidden);
    updateGroups();
  }

  for (const group of groups) {
    group.toggle.hidden = false;
    group.checkbox.hidden = false;
    group.toggle.addEventListener("click", () => {
      const expanded = group.children.hidden;
      if (!search.value.trim()) group.expanded = expanded;
      setExpanded(group, expanded);
    });
  }
  field.addEventListener("change", (event) => {
    const group = groupByCheckbox.get(event.target);
    if (group) {
      for (const { input } of matchingEnabled(group)) input.checked = group.checkbox.checked;
    }
    updateGroups();
    updateChips();
  });
  search.addEventListener("input", filter);
  search.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) event.preventDefault();
  });
  field.form?.addEventListener("reset", () =>
    queueMicrotask(() => {
      filter();
      updateChips();
    }),
  );
  filter();
  updateChips();
  control.hidden = false;
}

document.querySelectorAll("[data-tree-select]").forEach(mount);

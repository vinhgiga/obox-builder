class OboxPicker extends HTMLElement {
  connectedCallback() {
    if (this.dropdown) return;
    this.dropdown = this.querySelector("details");
    this.trigger = this.dropdown.querySelector("summary");
    this.pills = this.querySelector("[data-picker-pills]");
    this.clear = this.querySelector("[data-picker-clear]");
    this.search = this.querySelector("input[type=search]");
    this.choices = [...this.querySelectorAll("input[type=checkbox][name]")];
    this.branches = [...this.querySelectorAll("[data-picker-branch]")].map((node) => ({
      group: node.querySelector("[data-picker-group]"),
      choices: [...node.querySelectorAll("input[type=checkbox][name]")],
    }));

    this.addEventListener("change", (event) => {
      if (!event.target.matches("input[type=checkbox]")) return;
      const branch = this.branches.find(({ group }) => group === event.target);
      if (branch) {
        for (const choice of branch.choices) choice.checked = branch.group.checked;
      }
      this.sync();
    });
    this.addEventListener("click", (event) => {
      const toggle = event.target.closest("[data-picker-toggle]");
      if (!toggle) return;
      const children = toggle.closest("[data-picker-branch]").querySelector(":scope > ul");
      children.hidden = !children.hidden;
      toggle.setAttribute("aria-expanded", String(!children.hidden));
    });
    this.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && this.dropdown.open) {
        event.preventDefault();
        this.dropdown.open = false;
        this.trigger.focus();
      } else if (event.key === "Enter" && event.target === this.search) {
        event.preventDefault();
      } else if (event.key === "ArrowDown" && event.target === this.search) {
        event.preventDefault();
        this.choices.find((choice) => !choice.closest("label").hidden)?.focus();
      }
    });
    this.addEventListener("focusout", (event) => {
      if (event.relatedTarget && !this.contains(event.relatedTarget)) this.dropdown.open = false;
    });
    this.search?.addEventListener("input", () => {
      const query = this.search.value.trim().toLocaleLowerCase();
      for (const choice of this.choices) {
        const label = choice.closest("label");
        label.hidden = !label.textContent.toLocaleLowerCase().includes(query);
      }
    });
    this.dropdown.addEventListener("toggle", () => {
      if (this.dropdown.open) this.search?.focus();
    });
    this.clear.addEventListener("click", () => {
      for (const choice of this.choices) choice.checked = false;
      this.trigger.focus();
      this.sync();
    });
    this.sync();
  }

  sync() {
    for (const { group, choices } of this.branches) {
      const count = choices.filter((choice) => choice.checked).length;
      group.checked = count === choices.length;
      group.indeterminate = count > 0 && !group.checked;
    }
    const selected = this.choices.filter((choice) => choice.checked);
    this.clear.hidden = selected.length === 0;
    this.pills.replaceChildren();
    for (const choice of selected) {
      const label = choice.dataset.pickerLabel || choice.closest("label").textContent.trim();
      const pill = document.createElement("button");
      pill.type = "button";
      pill.className = "obox-picker-pill";
      pill.setAttribute("aria-label", `${this.clear.dataset.removeLabel || "Remove"} ${label}`);
      const icon = document.createElement("span");
      icon.className = "obox-picker-x";
      icon.setAttribute("aria-hidden", "true");
      pill.append(label, icon);
      pill.addEventListener("click", () => {
        choice.checked = false;
        this.sync();
        this.trigger.focus();
      });
      this.pills.append(pill);
    }
  }
}

customElements.define("obox-picker", OboxPicker);

document.addEventListener("click", (event) => {
  const path = event.composedPath();
  for (const dropdown of document.querySelectorAll("obox-picker details[open]")) {
    if (!path.includes(dropdown.closest("obox-picker"))) dropdown.open = false;
  }
});

for (const field of document.querySelectorAll("[data-nested-field]")) {
  const rows = field.querySelector("tbody");
  const template = field.querySelector("template");
  let nextId = 1;

  const renumber = () => {
    for (const [index, row] of Array.from(rows.rows).entries()) {
      row.querySelector("[data-row-index]").textContent = String(index + 1);
    }
  };

  field.addEventListener("click", (event) => {
    if (event.target.closest("[data-add-row]")) {
      const row = template.content.cloneNode(true);
      for (const element of row.querySelectorAll("[id], [for], [aria-describedby]")) {
        for (const attribute of ["id", "for", "aria-describedby"]) {
          const value = element.getAttribute(attribute);
          if (value) element.setAttribute(attribute, value.replaceAll("-NEW-", `-new${nextId}-`));
        }
      }
      nextId += 1;
      const input = row.querySelector("[data-row-value]:not([type=hidden])");
      rows.append(row);
      input?.focus();
    } else if (event.target.closest("[data-remove-row]")) {
      event.target.closest("[data-nested-row]").remove();
    }
    renumber();
  });

  field.closest("form").addEventListener("formdata", (event) => {
    const values = Array.from(rows.rows, (row) =>
      Object.fromEntries(
        Array.from(row.querySelectorAll("[data-row-value]"), (control) => [
          control.dataset.rowValue,
          control.type === "checkbox" ? control.checked : control.value,
        ]).filter(([, value]) => value !== ""),
      ),
    ).filter((row) =>
      Object.values(row).some((value) => (typeof value === "string" ? value.trim() : value)),
    );
    event.formData.set(field.dataset.nestedField, JSON.stringify(values));
  });
  renumber();
}

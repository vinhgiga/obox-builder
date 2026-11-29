for (const field of document.querySelectorAll("[data-condition-source]")) {
  const source = document.getElementById(field.dataset.conditionSource);
  const container = field.closest("[data-record-field]");
  if (!source || !container) continue;
  const update = () => {
    const active = source.value === field.dataset.conditionValue;
    container.hidden = !active;
    field.disabled = !active;
    field.required = active;
  };
  source.addEventListener("change", update);
  source.addEventListener("input", update);
  update();
}

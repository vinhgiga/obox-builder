document.addEventListener("htmx:afterSwap", (event) => {
  const target = event.detail.target;
  if (target.id !== "record-history") return;
  const panel = target.closest(".record-history");
  panel.hidden = false;
  panel.closest(".record-detail").querySelector("[data-history-open]")
    .setAttribute("aria-expanded", "true");
  panel.focus({ preventScroll: true });
});

document.addEventListener("click", (event) => {
  const close = event.target instanceof Element && event.target.closest("[data-history-close]");
  if (!close) return;
  const panel = close.closest(".record-history");
  const trigger = panel.closest(".record-detail").querySelector("[data-history-open]");
  panel.hidden = true;
  trigger.setAttribute("aria-expanded", "false");
  trigger.focus();
});

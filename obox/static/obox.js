function formOf(el) {
  return el?.form || el?.closest?.("form") || el?.closest?.("obox-view, dialog")?.querySelector("form") || null
}
function escapeRegex(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
}
function applyControlValue(input, value) {
  if (input.closest("template")) return
  if (input.type === "radio") input.checked = input.value === String(value ?? "")
  else if (input.type === "checkbox") input.checked = Boolean(value)
  else input.value = value ?? ""
  input.dispatchEvent(new Event("input", { bubbles: true }))
  input.dispatchEvent(new Event("change", { bubbles: true }))
}
window.obox = {
  fill(selector, value, root = document) {
    root.querySelectorAll(selector).forEach(input => applyControlValue(input, value))
  },
  patch(values, root = document) {
    for (const [key, value] of Object.entries(values || {})) {
      if (key === "elt") continue
      if (key.includes(".*.")) {
        const [rel, field] = key.split(".*.", 2)
        const pattern = new RegExp(`^${escapeRegex(rel)}-(?:\\d+|new-\\d+)-${escapeRegex(field)}$`)
        root.querySelectorAll("[name]").forEach(input => {
          if (!input.disabled && pattern.test(input.name)) applyControlValue(input, value)
        })
      } else {
        root.querySelectorAll('[name="' + CSS.escape(key) + '"]').forEach(input => applyControlValue(input, value))
      }
    }
  },
  refresh(name) {
    const el = document.getElementById("c-" + name)
    if (el) htmx.trigger(el, "obox:refresh")
  }
}
document.addEventListener("click", e => {
  if (e.target.closest(".navbar-account")) return
  document.querySelectorAll(".navbar-account[open]").forEach(menu => { menu.open = false })
}, true)
function charts() {
  for (const canvas of document.querySelectorAll("canvas[data-chart]")) {
    if (Chart.getChart(canvas)) continue
    const points = JSON.parse(canvas.dataset.chart)
    const grouped = !Array.isArray(points)
    const datasets = grouped ? points.datasets : [{
      label: canvas.dataset.chartLabel || "Count", data: points.map(p => p[1]),
      backgroundColor: "#176757", borderRadius: 4, maxBarThickness: 72
    }]
    const urls = grouped ? points.urls : points.map(p => p[2])
    const urlFor = hit => grouped
      ? urls?.[hit?.datasetIndex]?.[hit?.index]
      : urls?.[hit?.index]
    const chartType = canvas.dataset.chartType || "bar"
    new Chart(canvas, {
      type: chartType,
      data: {
        labels: grouped ? points.labels : points.map(p => p[0]),
        datasets
      },
      options: {
        maintainAspectRatio: false,
        animation: false,
        interaction: chartType === "doughnut"
          ? { mode: "nearest", intersect: true }
          : { mode: "index", intersect: false, axis: "x" },
        plugins: {
          legend: {
            display: chartType === "doughnut" || (grouped && datasets.length > 1),
            position: "bottom",
            labels: {
              generateLabels(chart) {
                return Chart.defaults.plugins.legend.labels.generateLabels(chart).map(item => {
                  const total = chart.data.datasets[item.datasetIndex]?.total
                  if (total == null) return item
                  const formatted = new Intl.NumberFormat(document.documentElement.lang).format(total)
                  return { ...item, text: `${item.text}: ${formatted}` }
                })
              }
            }
          }
        },
        scales: chartType === "doughnut" ? {} : { y: { beginAtZero: true, ticks: {
          precision: 0,
          callback: value => new Intl.NumberFormat(document.documentElement.lang).format(value)
        } } },
        onHover(_, hits) {
          canvas.style.cursor = hits.some(hit => urlFor(hit)) ? "pointer" : ""
        },
        onClick(event, hits, chart) {
          const hit = chart.getElementsAtEventForMode(
            event, "nearest", { axis: "x", intersect: false }, true
          )[0] ?? hits[0]
          const url = urlFor(hit)
          if (url) location.assign(url)
        }
      }
    })
  }
}
charts()
function formSnapshot(form) {
  return JSON.stringify([...new FormData(form)].map(([key, value]) =>
    [key, value instanceof File ? [value.name, value.size] : value]
  ))
}
function trackUnsavedForms(root = document) {
  const forms = root.matches?.("form[data-confirm-unsaved]")
    ? [root]
    : root.querySelectorAll?.("form[data-confirm-unsaved]") ?? []
  for (const form of forms) form.initialSnapshot = formSnapshot(form)
}
trackUnsavedForms()
function leaveRecord(form, action) {
  if (!form?.matches("[data-confirm-unsaved]") || form.initialSnapshot === formSnapshot(form)) return action()
  const dialog = document.getElementById("discard")
  dialog.returnValue = ""
  dialog.onclose = () => {
    dialog.onclose = null
    if (dialog.returnValue === "discard") action()
  }
  dialog.showModal()
}
document.addEventListener("click", e => {
  const link = e.target.closest(".app-tabs a, #grid-views a")
  const form = document.querySelector("#main form[data-confirm-unsaved]")
  if (!link || !form || link.href === location.href || form.initialSnapshot === formSnapshot(form)) return
  e.preventDefault()
  e.stopImmediatePropagation()
  leaveRecord(form, () => location.assign(link.href))
}, true)
window.addEventListener("beforeunload", e => {
  const form = document.querySelector("#main form[data-confirm-unsaved], #modal[open] form[data-confirm-unsaved]")
  if (!form || form.dataset.oboxSubmitted === "1") return
  if (form.initialSnapshot !== undefined && form.initialSnapshot !== formSnapshot(form)) {
    e.preventDefault()
    e.returnValue = ""
  }
})
document.addEventListener("submit", e => {
  const form = e.target.closest?.("form[data-confirm-unsaved]")
  if (form) {
    form.dataset.oboxSubmitted = "1"
    form.initialSnapshot = formSnapshot(form)
  }
})
document.addEventListener("obox:saved", () => {
  document.querySelectorAll("form[data-confirm-unsaved]").forEach(f => {
    delete f.dataset.oboxSubmitted
    f.initialSnapshot = formSnapshot(f)
  })
})
document.addEventListener("htmx:before:cleanup", e => {
  e.target.querySelectorAll("canvas[data-chart]").forEach(canvas => Chart.getChart(canvas)?.destroy())
})
document.addEventListener("click", e => {
  const add = e.target.closest("[data-add-row]")
  if (add) {
    const body = add.parentElement.querySelector("tbody")
    body.insertAdjacentHTML("beforeend", add.previousElementSibling.innerHTML.replaceAll("__index__", add.dataset.addRow++))
    const row = body.lastElementChild
    const order = row.querySelector('[name$="-order"]')
    if (order) order.value = 1 + Math.max(0, ...Array.from(body.querySelectorAll('[name$="-order"]:enabled'), i => Number(i.value)))
    row.querySelector("input[type=text]")?.focus()
    return
  }
  const actBtn = e.target.closest("[data-actions]")
  if (actBtn) {
    for (const act of JSON.parse(actBtn.dataset.actions)) {
      const targetEl = document.getElementById("c-" + act.target)
      if (!targetEl) continue
      if (act.op === "show") targetEl.hidden = false
      else if (act.op === "hide") targetEl.hidden = true
      else if (act.op === "toggle") targetEl.hidden = !targetEl.hidden
      else if (act.op === "refresh") htmx.trigger(targetEl, "obox:refresh")
      else if (act.op === "clear" || act.op === "set") {
        const val = act.op === "set" ? act.value : ""
        targetEl.querySelectorAll("input, select, textarea").forEach(i => applyControlValue(i, val))
      }
    }
    return
  }
  const removeNew = e.target.closest("[data-remove-new-row]")
  if (removeNew) { removeNew.closest("tr")?.remove(); return }
  const closeDlg = e.target.closest("[data-close-dialog]")
  if (closeDlg) { closeDlg.closest("dialog")?.close(); return }
  const panelToggle = e.target.closest("[data-panel-toggle]")
  if (panelToggle) {
    const panel = document.getElementById(panelToggle.dataset.panelToggle)
    if (panel) panel.hidden = !panel.hidden
    return
  }
  const fillBtn = e.target.closest("[data-fill]")
  if (fillBtn) {
    const spec = JSON.parse(fillBtn.dataset.fill)
    const form = formOf(fillBtn) || document
    Array.isArray(spec) ? obox.fill(spec[0], spec[1], form) : obox.patch(spec, form)
    return
  }
  const clearBtn = e.target.closest("[data-clear]")
  if (clearBtn) {
    for (const name of JSON.parse(clearBtn.dataset.clear))
      htmx.trigger(clearBtn, "obox:filter", { name, value: "" })
    return
  }
  const preset = e.target.closest("[data-period]")
  if (preset) {
    const now = new Date()
    const m = now.getMonth() - Number(preset.dataset.period === "last_month")
    const bounds = [new Date(now.getFullYear(), m, 1), new Date(now.getFullYear(), m + 1, 0)]
    const inputs = [...(preset.closest("[data-date-range]")?.querySelectorAll("obox-datepicker input") ?? [])]
    inputs.forEach((input, i) => {
      const d = bounds[i ? 1 : 0]
      applyControlValue(input, [d.getFullYear(), d.getMonth() + 1, d.getDate()].map(n => String(n).padStart(2, "0")).join("-"))
    })
  }
})
document.addEventListener("change", e => {
  if (e.target.matches("[data-delete-row]")) {
    for (const input of e.target.closest("tr").querySelectorAll(".form-control, .form-select, input[type=radio]"))
      input.disabled = e.target.checked
  }
  const pwToggle = e.target.closest?.("[data-toggle-password]")
  if (pwToggle) {
    const target = document.getElementById(pwToggle.dataset.togglePassword)
    if (target) target.type = pwToggle.checked ? "text" : "password"
  }
  const component = e.target.closest(".component")
  if (component) {
    if (component.hasAttribute("data-debounce")) {
      const timer = debounceTimers.get(component)
      if (timer) {
        clearTimeout(timer)
        debounceTimers.delete(component)
        emitComponent(component, e.target)
      }
    } else emitComponent(component, e.target)
    const error = component.querySelector("small")
    if (error) error.textContent = ""
  }
  clearFieldFeedback(e)
})
function recordList(list) {
  const url = new URL(list, location.href)
  const referrer = document.referrer && new URL(document.referrer)
  if (referrer && referrer.origin === url.origin && referrer.pathname === url.pathname)
    url.search = referrer.search
  else url.search = new URL(location.href).searchParams.get("_list") || ""
  return url
}
async function recordNeighbors(list, id) {
  const url = new URL(list)
  url.searchParams.set("_neighbors", id)
  try {
    const response = await fetch(url, {headers: {"HX-Request": "true"}})
    if (!response.ok) return []
    return (await response.json()).map(path => {
      if (!path) return null
      const target = new URL(path, location.href)
      if (list.search) target.searchParams.set("_list", list.search)
      return target.href
    })
  } catch { return [] }
}
function bindSteps(root, neighbors, open) {
  for (const button of root.querySelectorAll("[data-step]")) {
    const url = neighbors[button.dataset.step === "-1" ? 0 : 1]
    if (!url) continue
    button.disabled = false
    button.dataset.url = url
    button.onclick = () => open(url)
  }
}
async function pageNavigation() {
  const main = document.querySelector("#main")
  const form = main?.querySelector("form[data-record-list]")
  if (!form) return
  const list = recordList(form.dataset.recordList)
  const open = url => leaveRecord(form, () => location.assign(url))
  for (const close of main.querySelectorAll("[data-record-close]")) close.onclick = () => open(list)
  if (main.querySelector("[data-step]")) {
    const neighbors = await recordNeighbors(list, form.dataset.recordId)
    if (form.isConnected) bindSteps(main, neighbors, open)
  }
}
pageNavigation()
async function openNextRecord(list) {
  const url = recordList(list)
  const id = document.querySelector("form[data-record-id]")?.dataset.recordId
  const [, next] = await recordNeighbors(url, id)
  location.assign(next || url)
}
document.addEventListener("obox:saved", e => {
  const modal = document.querySelector("#modal")
  if (e.detail.next_list) {
    if (!modal?.open) return openNextRecord(e.detail.next_list)
    e.detail.next_url = modal.querySelector('[data-step="1"]')?.dataset.url
  }
  if (!modal?.open && !document.querySelector('#main [data-bulk]')) {
    if (e.detail.redirect) location.assign(e.detail.redirect)
    return
  }
  if (e.detail.next_url) htmx.ajax("GET", e.detail.next_url, {target: modal, swap: "innerHTML"})
  else if (modal?.open) {
    modal.close()
    modal.replaceChildren()
  }
  const main = document.querySelector("#main")
  if (main?.querySelector(".month, .table")) htmx.ajax("GET", location.href, {target: main, swap: "innerHTML"})
})
document.addEventListener("obox:patch", e => {
  obox.patch(e.detail, formOf(e.target) || document)
})
async function recordNavigation(modal) {
  const nav = modal.querySelector(".record-nav")
  modal.oncancel = null
  if (!nav) return
  const form = modal.querySelector("form")
  const leave = action => leaveRecord(form, action)
  modal.oncancel = e => {
    if (e.target !== modal) return
    e.preventDefault()
    leave(() => modal.close())
  }
  modal.onclose = () => {
    if (!modal.open) modal.replaceChildren()
  }
  nav.querySelector("[data-record-close]")?.addEventListener("click", () => leave(() => modal.close()))
  const view = document.querySelector("#main obox-view")
  const url = nav.dataset.record
  let neighbors
  if (view?.recordNeighbors) neighbors = await view.recordNeighbors(url)
  else {
    const events = Array.from(document.querySelectorAll("#main .month a.event"), a => a.pathname)
    const index = events.indexOf(url)
    neighbors = index < 0 ? [] : [events[index - 1], events[index + 1]]
  }
  bindSteps(nav, neighbors, url => leave(() => htmx.ajax("GET", url, {target: modal, swap: "innerHTML"})))
}
document.addEventListener("htmx:before:swap", e => {
  const { target, text } = e.detail.ctx
  if (target !== document.body || !text) return
  const marker = document.head.querySelector('meta[name="obox-head"]')
  if (!marker) return
  const incoming = new DOMParser()
    .parseFromString(text, "text/html")
    .head.querySelector('meta[name="obox-head"]')
  if (!incoming) return
  while (marker.nextSibling) marker.nextSibling.remove()
  for (let node = incoming.nextSibling; node; node = node.nextSibling)
    document.head.append(document.importNode(node, true))
})
document.addEventListener("htmx:after:swap", e => {
  const target = e.detail.ctx.target
  if (target?.id === "modal") {
    recordNavigation(target)
    if (!target.open) target.showModal()
    else target.querySelector(".form-control")?.focus({preventScroll:true})
    target.scrollTop = 0
  }
  if (target?.id === "main" || target === document.body) pageNavigation()
  trackUnsavedForms(target)
  charts()
})
document.addEventListener("htmx:after:request", e => {
  const { response, text } = e.detail.ctx
  if (response.status < 400 || (response.status === 422 && text.includes("hx-swap-oob"))) return
  e.preventDefault()
  const result = new DOMParser().parseFromString(text, "text/html")
  const fieldErrors = [...result.querySelectorAll("[data-field-error]")]
  const form = e.target.closest("form")
  if (fieldErrors.length && form) {
    form.querySelectorAll("[data-field-feedback]").forEach(feedback => feedback.remove())
    form.querySelectorAll(".is-invalid[aria-errormessage]").forEach(control => {
      control.classList.remove("is-invalid")
      control.removeAttribute("aria-invalid")
      control.removeAttribute("aria-errormessage")
    })
    let firstControl = null
    for (const fieldError of fieldErrors) {
      const name = fieldError.dataset.fieldError
      const picker = form.querySelector(`obox-picker[data-field="${CSS.escape(name)}"]`)
      const controls = Array.from(form.elements).filter(
        control => control.name === name
      )
      const control = controls[0]
      if (!control && !picker) continue
      const feedback = document.createElement("small")
      feedback.className = "text-danger d-block"
      feedback.dataset.fieldFeedback = ""
      feedback.textContent = fieldError.textContent
      feedback.id = (control?.id || name) + "-feedback"
      if (picker) {
        const box = picker.querySelector(".obox-picker-control") || picker
        box.classList.add("is-invalid")
        box.setAttribute("aria-invalid", "true")
        box.setAttribute("aria-errormessage", feedback.id)
        box.insertAdjacentElement("afterend", feedback)
        firstControl ??= picker.querySelector("summary") || box
      } else {
        controls.forEach(input => {
          input.classList.add("is-invalid")
          input.setAttribute("aria-invalid", "true")
          input.setAttribute("aria-errormessage", feedback.id)
        })
        const target = control.type === "radio" ? control.closest("[data-radio-group], .btn-group") || control : control
        target.insertAdjacentElement("afterend", feedback)
        firstControl ??= control
      }
    }
    if (firstControl) {
      firstControl.scrollIntoView({block: "nearest"})
      firstControl.focus({preventScroll: true})
      return
    }
  }
  const error = form?.querySelector(":scope > [role=alert]")
  if (error) {
    error.textContent = result.body.textContent
    error.hidden = false
    error.scrollIntoView({block: "nearest"})
    return
  }
  const modal = document.querySelector("dialog[open]")
  let notice = document.querySelector("#notice")
  if (modal) {
    notice = modal.querySelector("[role=alert]") || modal.appendChild(document.createElement("div"))
    notice.setAttribute("role", "alert")
    notice.className = "alert alert-danger m-2"
  }
  notice.textContent = result.body.textContent
  setTimeout(() => modal ? notice.remove() : notice.textContent = "", 5000)
})
document.addEventListener("input", clearFieldFeedback)
function clearFieldFeedback(e) {
  const picker = e.target.closest?.("obox-picker")
  if (picker) {
    const box = picker.querySelector(".obox-picker-control") || picker
    const feedback = box.nextElementSibling
    if (!feedback?.hasAttribute("data-field-feedback")) return
    feedback.remove()
    box.classList.remove("is-invalid")
    box.removeAttribute("aria-invalid")
    box.removeAttribute("aria-errormessage")
    return
  }
  const fields = e.target.form?.elements.namedItem(e.target.name)
  const control = fields instanceof RadioNodeList ? fields[0] : fields
  const target = control?.type === "radio" ? control.closest("[data-radio-group], .btn-group") || control : control
  const feedback = target?.nextElementSibling
  if (!feedback?.hasAttribute("data-field-feedback")) return
  feedback.remove()
  control.classList.remove("is-invalid")
}
document.addEventListener("obox:event", e => {
  const names = e.detail.names
  document.querySelectorAll("[data-refresh]").forEach(el => {
    if (el.dataset.refresh.split(" ").some(p => names.some(name => p === name || (p.endsWith("*") && name.startsWith(p.slice(0,-1))))))
      htmx.trigger(el, "obox:refresh")
  })
})
document.addEventListener("obox:toast", e => {
  const { message, color = "success" } = e.detail || {}
  if (!message) return
  const notice = document.querySelector("#notice")
  if (!notice) return
  clearTimeout(notice._timer)
  notice.dataset.color = color
  notice.textContent = message
  notice._timer = setTimeout(() => {
    notice.textContent = ""
    delete notice.dataset.color
  }, 4000)
})
const debounceTimers = new WeakMap()
const lastEmitted = new WeakMap()
function emitComponent(component, target) {
  const { name, value, type, checked } = target
  const next = type === "checkbox" && !checked ? "" : value
  if (component.hasAttribute("data-debounce")) {
    if (lastEmitted.get(target) === next) return
    lastEmitted.set(target, next)
  }
  const signal = component.dataset.emit
  if (signal) htmx.trigger(component, signal, { name, value: next })
  htmx.trigger(document.body, "obox:change-" + component.id.slice(2))
}
document.addEventListener("input", e => {
  const component = e.target.closest(".component[data-debounce]")
  if (!component) return
  const delay = Number(component.dataset.debounce) || 300
  clearTimeout(debounceTimers.get(component))
  debounceTimers.set(component, setTimeout(() => {
    debounceTimers.delete(component)
    emitComponent(component, e.target)
  }, delay))
})
document.addEventListener("submit", e => {
  const form = e.target.closest?.("form[data-prevent-double-submit]")
  if (!form) return
  if (form.dataset.submitting === "1") { e.preventDefault(); return }
  form.dataset.submitting = "1"
  setTimeout(() => { delete form.dataset.submitting }, 3000)
})
document.addEventListener("dragstart", e => {
  const resizeEl = e.target.closest?.("[data-resize-event-id]")
  if (resizeEl) {
    e.stopPropagation()
    e.dataTransfer?.setData(
      "text/plain",
      "resize:" + resizeEl.dataset.resizeEventId + ":" + (resizeEl.dataset.startDay || "")
    )
    return
  }
  const evEl = e.target.closest?.("[data-event-id]")
  if (!evEl) return
  e.dataTransfer?.setData("text/plain", evEl.dataset.eventId)
})
document.addEventListener("dragover", e => {
  if (e.target.closest?.("[data-move-url] [data-day]")) e.preventDefault()
})
document.addEventListener("drop", async e => {
  const dayCell = e.target.closest?.("[data-move-url] [data-day]")
  if (!dayCell) return
  e.preventDefault()
  const moveUrl = dayCell.closest("[data-move-url]")?.dataset.moveUrl
  const raw = e.dataTransfer?.getData("text/plain")
  if (!moveUrl || !raw) return
  const params = raw.startsWith("resize:")
    ? (() => {
        const [, id, startDay] = raw.split(":")
        const [s, en] = startDay && startDay <= dayCell.dataset.day
          ? [startDay, dayCell.dataset.day]
          : [dayCell.dataset.day, startDay || dayCell.dataset.day]
        return { id, date: s, end_date: en }
      })()
    : { id: raw, date: dayCell.dataset.day }
  const headers = JSON.parse(document.body.getAttribute("hx-headers:inherited") || "{}")
  const resp = await fetch(moveUrl, { method: "POST", headers, body: new URLSearchParams(params) })
  if (resp.ok) location.reload()
})
let calRangeStart = null
let calRangeRoot = null
function highlightCalendarRange(root, a, b) {
  const [lo, hi] = a <= b ? [a, b] : [b, a]
  root.querySelectorAll("[data-day]").forEach(cell => {
    const d = cell.dataset.day
    cell.classList.toggle("bg-primary-lt", Boolean(d && d >= lo && d <= hi))
  })
}
document.addEventListener("mousedown", e => {
  if (e.button !== 0 || e.target.closest("a, button, details, summary, [draggable]")) return
  const cell = e.target.closest?.("[data-range-create-url] [data-day]")
  if (!cell) return
  calRangeStart = cell.dataset.day
  calRangeRoot = cell.closest("[data-range-create-url]")
  highlightCalendarRange(calRangeRoot, calRangeStart, calRangeStart)
})
document.addEventListener("mouseover", e => {
  if (!calRangeStart || !calRangeRoot) return
  const cell = e.target.closest?.("[data-day]")
  if (cell && calRangeRoot.contains(cell)) highlightCalendarRange(calRangeRoot, calRangeStart, cell.dataset.day)
})
document.addEventListener("mouseup", e => {
  if (!calRangeStart || !calRangeRoot) return
  const root = calRangeRoot
  const start = calRangeStart
  calRangeStart = calRangeRoot = null
  const cell = e.target.closest?.("[data-day]")
  root.querySelectorAll("[data-day]").forEach(c => c.classList.remove("bg-primary-lt"))
  if (!cell || !root.contains(cell) || cell.dataset.day === start) return
  const [lo, hi] = start <= cell.dataset.day ? [start, cell.dataset.day] : [cell.dataset.day, start]
  const params = new URLSearchParams()
  if (root.dataset.dateField) params.set("initial." + root.dataset.dateField, lo)
  if (root.dataset.endField) params.set("initial." + root.dataset.endField, hi)
  const url = root.dataset.rangeCreateUrl + (root.dataset.rangeCreateUrl.includes("?") ? "&" : "?") + params
  if (root.dataset.rangeModal === "1") htmx.ajax("GET", url, { target: "#modal" })
  else location.assign(url)
})
customElements.define("obox-lookup", class extends HTMLElement {
  connectedCallback() {
    const [id, input, list] = this.children
    let timer
    input.oninput = () => {
      clearTimeout(timer)
      const q = input.value
      const choice = Array.from(list.options).find(o => o.value === q)
      id.value = choice?.dataset.id || ""
      input.setCustomValidity(q && !choice ? this.dataset.invalid : "")
      if (choice || q.trim().length < Number(this.dataset.min)) return
      timer = setTimeout(async () => {
        const params = new URLSearchParams({_options: this.dataset.key, q})
        const response = await fetch(this.dataset.url + "?" + params)
        if (!response.ok) return
        const options = await response.json()
        if (input.value !== q) return
        list.replaceChildren(...options.map(([key, label]) => {
          const option = document.createElement("option")
          option.value = label + " (#" + key + ")"
          option.dataset.id = key
          return option
        }))
      }, 250)
    }
  }
})

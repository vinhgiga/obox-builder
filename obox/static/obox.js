function formOf(el) {
  return el?.form || el?.closest?.("form") || el?.closest?.("obox-view, dialog")?.querySelector("form") || null
}
function scopeOf(form) {
  return form?.closest?.("dialog, obox-view") || form?.parentElement || document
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
    const form = root?.matches?.("form") ? root : root?.querySelector?.("form")
    if (form) syncGuards(form)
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
    const form = root?.matches?.("form") ? root : root?.querySelector?.("form")
    if (form) syncGuards(form)
  },
  refresh(name) {
    const el = document.getElementById("c-" + name)
    if (el) htmx.trigger(el, "obox:refresh")
  }
}
function readFormField(form, name) {
  const controls = Array.from(form.elements).filter(el => el.name === name && !el.disabled)
  if (!controls.length) return null
  if (controls[0].type === "radio") {
    const checked = controls.find(el => el.checked)
    return checked ? checked.value : null
  }
  if (controls[0].type === "checkbox") {
    if (controls.length === 1) return controls[0].checked
    const vals = controls.filter(el => el.checked).map(el => el.value)
    return vals.length ? vals : null
  }
  const picker = controls[0].closest("obox-datepicker")
  if (picker) return picker.value || null
  const val = controls[0].value
  return val === "" ? null : val
}
function inlinePrefixes(form, rel) {
  const pattern = new RegExp(`^${escapeRegex(rel)}-(?:\\d+|new-\\d+)-id$`)
  const prefixes = []
  for (const el of form.elements) {
    if (!el.name || !pattern.test(el.name)) continue
    const prefix = el.name.slice(0, -2)
    const del = form.elements.namedItem(prefix + "delete")
    if (del && del.checked) continue
    prefixes.push(prefix)
  }
  return prefixes
}
function evalGuardOps(actual, ops) {
  const val = actual === "" ? null : actual
  const insensitive = ops.mode === "insensitive"
  for (const [k, target] of Object.entries(ops)) {
    if (k === "mode") continue
    if (k === "empty") {
      if (val !== null && val !== "") return false
    } else if (k === "filled") {
      if (val === null || val === "") return false
    } else if (k === "not") {
      if (evalGuardOps(val, target)) return false
    } else if (k === "equals") {
      if ((val === null) !== (target === null)) return false
      if (val !== null && String(val) !== String(target)) return false
    } else if (k === "in" || k === "notIn") {
      const items = target.map(x => x === null ? null : String(x))
      const matched = items.includes(val === null ? null : String(val))
      if ((k === "in" && !matched) || (k === "notIn" && matched)) return false
    } else if (k === "contains" || k === "startsWith" || k === "endsWith") {
      if (val === null) return false
      const left = insensitive ? String(val).toLowerCase() : String(val)
      const right = insensitive ? String(target).toLowerCase() : String(target)
      if (k === "contains" && !left.includes(right)) return false
      if (k === "startsWith" && !left.startsWith(right)) return false
      if (k === "endsWith" && !left.endsWith(right)) return false
    } else if (k === "lt" || k === "lte" || k === "gt" || k === "gte") {
      if (val === null || target === null) return false
      const numeric = typeof target === "number"
      const lhs = numeric ? Number(val) : String(val)
      const rhs = numeric ? target : String(target)
      if (numeric && Number.isNaN(lhs)) return false
      if (k === "lt" && !(lhs < rhs)) return false
      if (k === "lte" && !(lhs <= rhs)) return false
      if (k === "gt" && !(lhs > rhs)) return false
      if (k === "gte" && !(lhs >= rhs)) return false
    }
  }
  return true
}
function evalGuardRule(rule, form, prefix = "") {
  if (typeof rule === "boolean") return rule
  if (!rule || typeof rule !== "object") return true
  for (const [k, v] of Object.entries(rule)) {
    if (k === "AND") {
      if (!v.every(part => evalGuardRule(part, form, prefix))) return false
    } else if (k === "OR") {
      if (!v.some(part => evalGuardRule(part, form, prefix))) return false
    } else if (k === "NOT") {
      if (evalGuardRule(v, form, prefix)) return false
    } else if (v && typeof v === "object" && ("some" in v || "none" in v || "every" in v)) {
      const prefixes = inlinePrefixes(form, prefix + k)
      if ("some" in v && !prefixes.some(p => evalGuardRule(v.some, form, p))) return false
      if ("none" in v && prefixes.some(p => evalGuardRule(v.none, form, p))) return false
      if ("every" in v && !prefixes.every(p => evalGuardRule(v.every, form, p))) return false
    } else {
      if (!evalGuardOps(readFormField(form, prefix + k), v)) return false
    }
  }
  return true
}
function syncGuards(form) {
  if (!form) return
  const scope = scopeOf(form)
  const buttons = [...scope.querySelectorAll("[data-when]")].filter(btn => formOf(btn) === form)
  if (!buttons.length) return
  const messages = []
  for (const btn of buttons) {
    btn._whenRule ??= JSON.parse(btn.dataset.when)
    const ok = evalGuardRule(btn._whenRule, form)
    btn.disabled = !ok
    if (!ok && btn.dataset.whenMessage && !messages.includes(btn.dataset.whenMessage))
      messages.push(btn.dataset.whenMessage)
  }
  const alerts = scope.querySelector("[data-guard-alerts]")
  if (!alerts) return
  alerts.hidden = !messages.length
  alerts.replaceChildren(...messages.map(msg => {
    const box = document.createElement("div")
    box.className = "alert alert-warning mb-0 py-2 px-3 d-flex align-items-center gap-2"
    const ico = document.createElement("i")
    ico.className = "icon ti ti-alert-circle"
    ico.setAttribute("aria-hidden", "true")
    const text = document.createElement("span")
    text.textContent = msg
    box.append(ico, text)
    return box
  }))
}
function syncAllGuards(root = document) {
  const forms = root?.matches?.("form") ? [root] : [...(root?.querySelectorAll?.("form") ?? [])]
  for (const form of forms) syncGuards(form)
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
syncAllGuards()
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
document.addEventListener("htmx:before:cleanup", e => {
  e.target.querySelectorAll("canvas[data-chart]").forEach(canvas => Chart.getChart(canvas)?.destroy())
})
document.addEventListener("click", e => {
  const add = e.target.closest("[data-add-row]")
  if (!add) return
  const body = add.parentElement.querySelector("tbody")
  const html = add.previousElementSibling.innerHTML.replaceAll("__index__", add.dataset.addRow++)
  body.insertAdjacentHTML("beforeend", html)
  const row = body.lastElementChild
  const order = row.querySelector('[name$="-order"]')
  if (order) {
    const orders = body.querySelectorAll('[name$="-order"]:enabled')
    order.value = 1 + Math.max(0, ...Array.from(orders, input => Number(input.value)))
  }
  row.querySelector("input[type=text]")?.focus()
  syncGuards(add.closest("form"))
})
document.addEventListener("change", e => {
  if (!e.target.matches("[data-delete-row]")) return
  const inputs = e.target.closest("tr").querySelectorAll(".form-control, .form-select, input[type=radio]")
  for (const input of inputs) input.disabled = e.target.checked
  syncGuards(e.target.form)
})
document.addEventListener("click", e => {
  const actBtn = e.target.closest("[data-actions]")
  if (actBtn) {
    for (const act of JSON.parse(actBtn.dataset.actions)) {
      const targetEl = document.getElementById("c-" + act.target)
      if (!targetEl) continue
      if (act.op === "show") targetEl.hidden = false
      else if (act.op === "hide") targetEl.hidden = true
      else if (act.op === "toggle") targetEl.hidden = !targetEl.hidden
      else if (act.op === "refresh") htmx.trigger(targetEl, "obox:refresh")
      else if (act.op === "clear") {
        targetEl.querySelectorAll("input, select, textarea").forEach(input => applyControlValue(input, ""))
      } else if (act.op === "set") {
        targetEl.querySelectorAll("input, select, textarea").forEach(input => applyControlValue(input, act.value))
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
    if (Array.isArray(spec)) obox.fill(spec[0], spec[1], form)
    else obox.patch(spec, form)
    return
  }
  const clearBtn = e.target.closest("[data-clear]")
  if (clearBtn) {
    for (const name of JSON.parse(clearBtn.dataset.clear))
      htmx.trigger(clearBtn, "obox:filter", { name, value: "" })
  }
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
  syncAllGuards(target)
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
document.addEventListener("input", e => {
  clearFieldFeedback(e)
  if (e.target.form) syncGuards(e.target.form)
})
document.addEventListener("change", e => {
  clearFieldFeedback(e)
  if (e.target.form) syncGuards(e.target.form)
})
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
document.addEventListener("click", e => {
  const preset = e.target.closest("[data-period]")
  if (!preset) return
  const now = new Date()
  const month = now.getMonth() - Number(preset.dataset.period === "last_month")
  const first = new Date(now.getFullYear(), month, 1)
  const last = new Date(now.getFullYear(), month + 1, 0)
  const range = preset.closest("[data-date-range]")
  const inputs = [...(range?.querySelectorAll("obox-datepicker input") ?? [])]
  inputs.forEach((input,i) => {
    const date = i ? last : first
    input.value = [date.getFullYear(),date.getMonth()+1,date.getDate()].map(n => String(n).padStart(2,"0")).join("-")
  })
  inputs.forEach(input => input.dispatchEvent(new Event("input", { bubbles:true })))
  inputs.forEach(input => input.dispatchEvent(new Event("change", { bubbles:true })))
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
document.addEventListener("change", e => {
  const component = e.target.closest(".component")
  if (!component) return
  if (component.hasAttribute("data-debounce")) {
    const timer = debounceTimers.get(component)
    if (timer) {
      clearTimeout(timer)
      debounceTimers.delete(component)
      emitComponent(component, e.target)
    }
  } else {
    emitComponent(component, e.target)
  }
  const error = component.querySelector("small")
  if (error) error.textContent = ""
})



document.addEventListener("change", e => {
  const pwToggle = e.target.closest?.("[data-toggle-password]")
  if (pwToggle) {
    const target = document.getElementById(pwToggle.dataset.togglePassword)
    if (target) target.type = pwToggle.checked ? "text" : "password"
  }
})
document.addEventListener("submit", e => {
  const form = e.target.closest?.("form[data-prevent-double-submit]")
  if (!form) return
  if (form.dataset.submitting === "1") { e.preventDefault(); return }
  form.dataset.submitting = "1"
  setTimeout(() => { delete form.dataset.submitting }, 3000)
})
document.addEventListener("dragstart", e => {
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
  const eventId = e.dataTransfer?.getData("text/plain")
  if (!moveUrl || !eventId) return
  const body = new URLSearchParams({ id: eventId, date: dayCell.dataset.day })
  const headers = JSON.parse(document.body.getAttribute("hx-headers:inherited") || "{}")
  const resp = await fetch(moveUrl, { method: "POST", headers, body })
  if (resp.ok) location.reload()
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

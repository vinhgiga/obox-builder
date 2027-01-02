customElements.define("obox-view", class extends HTMLElement {
  connectedCallback() {
    if (!this.ready) {
      this.ready = true
      queueMicrotask(() => setupView(this))
    }
  }
})

window.addEventListener("popstate", () => {
  const grid = document.querySelector("#main obox-view")
  if (grid?._reload) grid._reload(location.href, false)
})

function isFocusedTextInput(node) {
  const active = document.activeElement
  return !!(
    active &&
    node.contains(active) &&
    active.matches("input:not([type=radio],[type=checkbox]), textarea")
  )
}

function syncToolbar(current, incoming) {
  const nextChildren = [...incoming.children]
  const curById = new Map()
  for (const child of [...current.children]) {
    if (child.id) curById.set(child.id, child)
  }
  const used = new Set()
  let cursor = current.firstElementChild
  for (const next of nextChildren) {
    let existing = next.id ? curById.get(next.id) : null
    if (
      !existing &&
      cursor &&
      !cursor.id &&
      !next.id &&
      cursor.tagName === next.tagName &&
      cursor.className === next.className
    ) {
      existing = cursor
    }
    if (existing) {
      if (existing !== cursor) current.insertBefore(existing, cursor)
      if (existing.classList.contains("obox-layout") && next.classList.contains("obox-layout")) {
        syncToolbar(existing, next)
        used.add(existing)
        cursor = existing.nextElementSibling
      } else if (isFocusedTextInput(existing)) {
        used.add(existing)
        cursor = existing.nextElementSibling
      } else {
        const clone = document.importNode(next, true)
        existing.replaceWith(clone)
        htmx.process(clone)
        used.add(clone)
        cursor = clone.nextElementSibling
      }
    } else {
      const clone = document.importNode(next, true)
      current.insertBefore(clone, cursor)
      htmx.process(clone)
      used.add(clone)
    }
  }
  for (const child of [...current.children]) {
    if (!used.has(child) && !isFocusedTextInput(child)) child.remove()
  }
}

function setupView(grid) {
  const views = grid.querySelector("#grid-views")
  if (views) {
    const toggle = grid.querySelector(".grid-toggle")
    const setOpen = open => {
      views.hidden = !open
      toggle?.setAttribute("aria-expanded", open)
    }
    const wide = window.innerWidth > 820
    let open = wide
    try { open = wide && sessionStorage.getItem("obox.views") !== "closed" } catch {}
    setOpen(open)
    toggle?.addEventListener("click", () => {
      setOpen(views.hidden)
      if (wide) {
        try { sessionStorage.setItem("obox.views", views.hidden ? "closed" : "open") } catch {}
      }
    })
    views.querySelector("input").oninput = e => {
      const term = e.target.value.trim().toLowerCase()
      for (const link of views.querySelectorAll("a")) link.hidden = !link.textContent.toLowerCase().includes(term)
    }
  }
  grid.addEventListener("keydown", e => {
    if (e.key === "Escape") e.target.closest("details")?.removeAttribute("open")
  })
  let pending, controller
  async function reload(href, push) {
    controller?.abort()
    controller = new AbortController()
    try {
      const response = await fetch(href, {
        headers: { "HX-Request": "true" },
        signal: controller.signal,
      })
      const text = await response.text()
      if (!response.ok || !grid.isConnected) return
      const doc = new DOMParser().parseFromString(text, "text/html")
      const incoming = doc.querySelector("obox-view")
      if (!incoming) return
      if (push) history.pushState({ oboxGrid: true }, "", href)
      for (const key of ["config", "page", "total", "size"]) {
        if (incoming.dataset[key] != null) grid.dataset[key] = incoming.dataset[key]
        else delete grid.dataset[key]
      }
      const curBody = grid.querySelector(".view-body")
      const nextBody = incoming.querySelector(".view-body")
      if (curBody && nextBody) {
        curBody.replaceChildren(...[...nextBody.childNodes].map(n => document.importNode(n, true)))
        htmx.process(curBody)
      }
      const curTools = grid.querySelector(".grid-tools")
      const nextTools = incoming.querySelector(".grid-tools")
      if (curTools && nextTools) {
        for (const nextMenu of nextTools.querySelectorAll(":scope > details[data-menu]")) {
          const curMenu = curTools.querySelector(`:scope > details[data-menu="${nextMenu.dataset.menu}"]`)
          if (curMenu) {
            const clone = document.importNode(nextMenu, true)
            curMenu.replaceWith(clone)
            htmx.process(clone)
          }
        }
        const curCustom = curTools.querySelector(".grid-custom")
        const nextCustom = nextTools.querySelector(".grid-custom")
        if (curCustom && nextCustom) syncToolbar(curCustom, nextCustom)
      }
      grid._teardown?.()
      if (grid.dataset.config) grid._teardown = setupGrid(grid)
    } catch (err) {
      if (err?.name !== "AbortError") throw err
    }
  }
  grid._reload = reload
  grid.addEventListener("obox:filter", ({ detail: { name, value } }) => {
    const first = !pending
    const url = pending ??= new URL(location.href)
    url.searchParams.delete("page")
    if (value) url.searchParams.set(name, value)
    else url.searchParams.delete(name)
    if (first) queueMicrotask(() => {
      const targetUrl = pending
      pending = null
      if (targetUrl) reload(targetUrl.href, true)
    })
  })
  if (grid.dataset.config) grid._teardown = setupGrid(grid)
}

function setupGrid(grid) {
  const observers = []
  const config = JSON.parse(grid.dataset.config)
  const {fields, labels, filters} = config
  const t = message => config.messages?.[message] || message
  const number = new Intl.NumberFormat(document.documentElement.lang)
  const menu = key => grid.querySelector('[data-menu="' + key + '"]')
  const editor = key => menu(key).querySelector("[data-editor]")
  const count = (key, n) => menu(key).querySelector(".tool-count").textContent = n || ""
  const el = (tag, className = "") => Object.assign(document.createElement(tag), {className})
  function icon(name) {
    const glyph = el("i", "icon ti " + name)
    glyph.setAttribute("aria-hidden", "true")
    return glyph
  }
  function button(text, click, glyph, compact = false) {
    const btn = Object.assign(el("button", "btn btn-sm"), {onclick: click})
    if (glyph) btn.append(icon(glyph))
    if (compact) {
      btn.classList.add("btn-icon")
      btn.setAttribute("aria-label", text)
      btn.title = text
    } else btn.append(text)
    return btn
  }
  function select(options, value, title) {
    const input = el("select", "form-select form-select-sm")
    input.setAttribute("aria-label", title)
    for (const [k, label] of Object.entries(options)) input.add(new Option(label, k))
    if (Object.hasOwn(options, value)) input.value = value
    return input
  }
  function datepicker(kind) {
    const picker = el("obox-datepicker", "input-group input-group-sm")
    picker.dataset.dateKind = kind === "datetime" ? "datetime-local" : "date"
    picker.dataset.weekStart = "0"
    if (kind === "date") picker.dataset.placeholder = t("Enter a date")
    picker.dataset.invalidDate = t("Invalid date.")
    picker.dataset.invalidDatetime = t("Invalid date and time.")
    const input = Object.assign(el("input", "form-control form-control-sm"), {type:"text", placeholder:t("Value…")})
    input.setAttribute("aria-label", t("Value"))
    const trigger = Object.assign(el("button", "btn btn-sm btn-icon"), {type:"button"})
    trigger.setAttribute("data-date-toggle", "")
    trigger.setAttribute("aria-haspopup", "dialog")
    trigger.setAttribute("aria-expanded", "false")
    trigger.setAttribute("aria-label", t("Open calendar"))
    trigger.title = t("Open calendar")
    trigger.hidden = true
    trigger.append(icon("ti-calendar"))
    const popup = Object.assign(el("div", "date-picker-popover"), {hidden:true})
    popup.setAttribute("role", "dialog")
    popup.setAttribute("aria-label", t("Calendar"))
    const calendar = el("div")
    calendar.setAttribute("data-date-calendar", "")
    popup.append(calendar)
    picker.append(input, trigger, popup)
    return picker
  }
  function apply(key, value) {
    const url = new URL(location.href)
    const params = url.searchParams
    params.delete("page")
    if (key === "where") {
      for (const k of [...params.keys()]) if (k.startsWith("f.")) params.delete(k)
    }
    if (value == null) params.delete(key)
    else params.set(key, value)
    location.assign(url)
  }
  const form = menu("find").querySelector("form")
  if (form) form.onsubmit = e => {
    e.preventDefault()
    apply("q", form.elements.q.value.trim() || null)
  }
  for (const item of grid.querySelectorAll("[data-menu]")) item.ontoggle = () => {
    if (!item.open) return
    const close = e => {
      if (!item.contains(e.target)) item.open = false
    }
    document.addEventListener("pointerdown", close)
    item.addEventListener("toggle", () => document.removeEventListener("pointerdown", close), {once:true})
    item.querySelector("input[type=search]")?.focus()
  }

  let dragged, target
  function clearDrop() {
    target?.removeAttribute("data-drop")
    target = null
  }
  function move(row, sibling, after) {
    if (after) sibling.after(row)
    else sibling.before(row)
    if (row.parentElement === fieldList) {
      order = [...fieldList.children].map(item => item.dataset.key)
      try { localStorage.setItem(orderPref, JSON.stringify(order)) } catch {}
      persistPrefs()
      arrange()
      find.oninput()
    }
  }
  function grip(row) {
    const handle = button(t("Drag to reorder or use ↑ ↓"), null, "ti-grip-vertical", true)
    handle.classList.add("grid-grip")
    handle.draggable = true
    handle.ondragstart = e => {
      dragged = row
      e.dataTransfer.effectAllowed = "move"
      e.dataTransfer.setData("text/plain", handle.title)
      e.dataTransfer.setDragImage(row, e.clientX - row.getBoundingClientRect().left, 12)
      row.classList.add("grid-dragging")
    }
    handle.ondragend = () => {
      row.classList.remove("grid-dragging")
      dragged = null
      clearDrop()
    }
    handle.onkeydown = e => {
      if (!["ArrowUp","ArrowDown"].includes(e.key)) return
      e.preventDefault()
      const down = e.key === "ArrowDown"
      const direction = down ? "nextElementSibling" : "previousElementSibling"
      let sibling = row[direction]
      while (sibling?.hidden) sibling = sibling[direction]
      if (sibling) move(row,sibling,down)
      handle.focus()
    }
    return handle
  }
  grid.ondragover = e => {
    if (!dragged) return
    clearDrop()
    let row = e.target
    while (row && row.parentElement !== dragged.parentElement) row = row.parentElement
    if (!row || row === dragged) return
    e.preventDefault()
    e.dataTransfer.dropEffect = "move"
    const {top,height} = row.getBoundingClientRect()
    row.dataset.drop = e.clientY < top + height/2 ? "before" : "after"
    target = row
  }
  grid.ondrop = e => {
    if (!dragged) return
    e.preventDefault()
    if (target?.contains(e.target)) move(dragged,target,target.dataset.drop === "after")
    clearDrop()
  }

  const pref = "obox.fields:" + location.pathname
  const orderPref = "obox.order:" + location.pathname
  const widthPref = "obox.widths:" + location.pathname
  const minWidth = 60
  const choices = editor("fields")
  const fieldList = el("div")
  const heads = new Map([...grid.querySelectorAll("thead [data-field]")].map(th => [th.dataset.field,th]))
  const hidden = new Set()
  const widths = {}
  let order = fields
  let prefSaveTimer = null
  function persistPrefs() {
    if (!config.grid_name) return
    clearTimeout(prefSaveTimer)
    prefSaveTimer = setTimeout(() => {
      const token = document.querySelector('meta[name="csrf-token"]')?.content || ""
      fetch("/_grid/" + encodeURIComponent(config.grid_name) + "/prefs", {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-CSRF-Token": token},
        body: JSON.stringify({hidden: [...hidden], order, widths}),
      }).catch(() => {})
    }, 300)
  }
  function setWidth(key, width) {
    const head = heads.get(key)
    if (!head) return
    if (width == null) {
      head.style.width = ""
      delete widths[key]
    } else {
      const size = Math.max(minWidth, Math.round(width))
      head.style.width = size + "px"
      widths[key] = size
    }
  }
  function saveWidths() {
    try {
      if (Object.keys(widths).length) localStorage.setItem(widthPref, JSON.stringify(widths))
      else localStorage.removeItem(widthPref)
    } catch {}
    persistPrefs()
  }
  try {
    const serverPrefs = config.prefs && typeof config.prefs === "object" ? config.prefs : {}
    const saved = Array.isArray(serverPrefs.order) ? serverPrefs.order : JSON.parse(localStorage.getItem(orderPref) || "[]")
    order = [...new Set([...saved, ...fields])].filter(key => fields.includes(key))
    const savedHidden = Array.isArray(serverPrefs.hidden) ? serverPrefs.hidden : JSON.parse(localStorage.getItem(pref) || "[]")
    for (const key of savedHidden) if (fields.includes(key)) hidden.add(key)
    const savedWidths = serverPrefs.widths && typeof serverPrefs.widths === "object" ? serverPrefs.widths : JSON.parse(localStorage.getItem(widthPref) || "{}")
    if (savedWidths && typeof savedWidths === "object") {
      for (const key of fields) {
        const size = Number(savedWidths[key])
        if (Number.isFinite(size) && size > 0) setWidth(key, size)
      }
    }
  } catch {}
  for (const [key, head] of heads) {
    const handle = el("span", "grid-resize")
    handle.setAttribute("aria-hidden", "true")
    handle.onpointerdown = e => {
      if (e.pointerType === "mouse" && e.button !== 0) return
      e.preventDefault()
      e.stopPropagation()
      const dir = getComputedStyle(grid).direction === "rtl" ? -1 : 1
      const startX = e.clientX
      const startWidth = head.getBoundingClientRect().width
      let changed = false
      try { handle.setPointerCapture(e.pointerId) } catch {}
      handle.dataset.resizing = ""
      document.documentElement.classList.add("grid-resizing")
      const move = event => {
        if (event.pointerId !== e.pointerId) return
        if (!grid.isConnected) return stop(event)
        changed = true
        setWidth(key, startWidth + (event.clientX - startX) * dir)
      }
      const stop = event => {
        if (event.pointerId !== e.pointerId) return
        window.removeEventListener("pointermove", move)
        window.removeEventListener("pointerup", stop)
        window.removeEventListener("pointercancel", stop)
        try { if (handle.hasPointerCapture(e.pointerId)) handle.releasePointerCapture(e.pointerId) } catch {}
        delete handle.dataset.resizing
        document.documentElement.classList.remove("grid-resizing")
        if (changed) saveWidths()
      }
      window.addEventListener("pointermove", move)
      window.addEventListener("pointerup", stop)
      window.addEventListener("pointercancel", stop)
    }
    handle.ondblclick = e => {
      e.preventDefault()
      e.stopPropagation()
      setWidth(key, null)
      saveWidths()
    }
    head.append(handle)
  }
  function arrange() {
    grid.querySelector("thead tr").append(...order.map(k => heads.get(k)))
  }
  arrange()
  function columns(root) {
    for (const cell of root.querySelectorAll("[data-field]")) cell.hidden = hidden.has(cell.dataset.field)
  }
  function sync(save = true) {
    count("fields", hidden.size)
    for (const box of choices.querySelectorAll("input[type=checkbox]")) box.checked = !hidden.has(box.value)
    columns(grid)
    try { localStorage.setItem(pref, JSON.stringify([...hidden])) } catch {}
    if (save) persistPrefs()
  }
  function fieldSearch(root, list, placeholder = t("Find a field")) {
    const lookup = Object.assign(el("input"), {type:"search",placeholder})
    lookup.setAttribute("aria-label", lookup.placeholder)
    const empty = el("div","grid-empty")
    empty.textContent = t("No fields found")
    lookup.oninput = () => {
      const term = lookup.value.trim().toLowerCase()
      for (const item of list.children) item.hidden = !item.textContent.toLowerCase().includes(term)
      empty.hidden = !!list.querySelector(":scope > :not([hidden])")
    }
    list.className = "grid-options"
    root.append(lookup,list,empty)
    lookup.oninput()
    return lookup
  }
  function fieldIcon(key) {
    return heads.get(key)?.querySelector("i")?.cloneNode() || icon("ti-letter-case")
  }
  function fieldPicker(root, keys, choose, placeholder) {
    const choices = el("div")
    for (const key of keys) {
      const option = button(labels[key], () => {
        lookup.value = ""
        lookup.oninput()
        choose(key)
      })
      option.prepend(fieldIcon(key))
      option.value = key
      choices.append(option)
    }
    root.append(icon("ti-search"))
    const lookup = fieldSearch(root, choices, placeholder)
    lookup.onkeydown = e => {
      if (e.key === "Enter") choices.querySelector("button:not([hidden]):enabled")?.click()
    }
    return {lookup, choices}
  }
  for (const key of order) {
    const row = el("div","grid-rule")
    row.dataset.key = key
    const label = el("label")
    const box = Object.assign(el("input"), {type:"checkbox", value:key})
    box.onchange = () => {
      if (box.checked) hidden.delete(key)
      else hidden.add(key)
      sync(false)
    }
    label.append(box, fieldIcon(key), labels[key])
    row.append(label,grip(row))
    fieldList.append(row)
  }
  fieldSearch(choices,fieldList)
  const actions = el("div","grid-field-actions")
  actions.append(button(t("Hide all"), () => {fields.forEach(k => hidden.add(k)); sync(); find.oninput()}),
    button(t("Show all"), () => {hidden.clear(); sync(); find.oninput()}))
  choices.append(actions)
  sync(false)

  function controls(key, read, clear) {
    menu(key).classList.toggle("has-rules", !!editor(key).querySelector(".grid-rule"))
    menu(key).querySelector("[data-clear]").onclick = clear
    menu(key).querySelector("[data-apply]").onclick = () => apply(key === "filter" ? "where" : key, read())
  }
  function removable(list, row, actions = row) {
    actions.append(button(t("Remove"), () => row.remove(), "ti-trash", true), grip(row))
    list.append(row)
  }
  for (const key of ["sort","group"]) {
    const list = el("div")
    const keys = key === "sort" ? fields : Object.keys(labels)
    const options = Object.fromEntries(keys.map(k => [k, labels[k]]))
    const selected = () => [...list.children].map(row => row.firstChild.value)
    function add(order) {
      const name = order.replace(/^-/, "")
      const row = el("div","grid-rule")
      const field = select(options, name, t("Field"))
      field.onfocus = () => {
        for (const opt of field.options) opt.disabled = opt.value !== field.value && selected().includes(opt.value)
      }
      row.append(field, select({"asc":t("Ascending"),desc:t("Descending")}, order.startsWith("-") ? "desc" : "asc", t("Order")))
      removable(list,row)
    }
    const orders = config[key].filter(k => keys.includes(k.replace(/^-/, "")))
    orders.forEach(add)
    count(key, orders.length)
    list.className = "grid-orders"
    const picker = el("div","grid-picker")
    const {lookup, choices} = fieldPicker(picker,keys,name => {
      add(name)
      picker.classList.remove("show")
      list.lastChild.firstChild.focus()
    })
    function refresh() {
      const used = selected()
      for (const option of choices.children) option.disabled = used.includes(option.value)
      more.hidden = used.length === keys.length
    }
    const more = button(t(key === "sort" ? "Add sort field" : "Add group field"), () => {
      picker.classList.toggle("show")
      lookup.focus()
    }, "ti-plus")
    const listObserver = new MutationObserver(refresh)
    listObserver.observe(list,{childList:true})
    observers.push(listObserver)
    list.onchange = refresh
    refresh()
    editor(key).append(list,more,picker)
    controls(key, () => [...list.children].map(row =>
      (row.children[1].value === "desc" ? "-" : "") + row.firstChild.value).join(","), () => list.replaceChildren())
    if (key === "sort") for (const head of grid.querySelectorAll("thead [data-field]")) {
      const order = orders.find(k => k.replace(/^-/, "") === head.dataset.field)
      if (order) head.firstChild.append(icon(order.startsWith("-") ? "ti-arrow-down" : "ti-arrow-up"))
    }
  }

  if (menu("filter")) {
    const options = Object.fromEntries(Object.keys(filters).map(k => [k,labels[k]]))
    let active = 0
    function group(root, data, depth = 0) {
      const list = el("div","grid-conditions")
      let logic = data.OR ? "OR" : "AND"
      const heading = el("div","filter-heading")
      const title = el("span")
      function combine(value) {
        logic = value
        title.textContent = !depth ? t("In this view, show records") :
          logic === "AND" ? t("All of the following are true…") : t("Any of the following are true…")
        for (const join of list.querySelectorAll(":scope > .grid-rule > select")) join.value = logic
      }
      combine(logic)
      const condition = button(t("Add condition"), () => add(), "ti-plus", !!depth)
      const actions = depth ? heading : root
      heading.append(title)
      if (!depth) {
        list.dataset.empty = t("No filter conditions are applied")
        const picker = el("div","filter-lookup")
        fieldPicker(picker, Object.keys(options), key => {
          add({[key]:{equals:""}})
          list.lastChild.querySelector(".filter-line select").focus()
        }, t("Find a field to filter by"))
        root.append(picker)
      }
      root.append(heading,list)
      actions.append(condition)
      if (depth < 3) actions.append(button(t("Add condition group"),
        () => add({[logic === "AND" ? "OR" : "AND"]:[{}]}), depth ? "ti-layout-list" : "ti-plus", !!depth))
      function add(clause = {}) {
        const row = el("div","grid-rule")
        row.dataset.where = t("Where")
        const join = select({AND:t("and"), OR:t("or")}, logic, t("Combine"))
        join.onchange = () => combine(join.value)
        row.append(join)
        const [name, raw] = Object.entries(clause || {})[0] || []
        if ((name === "AND" || name === "OR") && Object.keys(clause).length === 1) {
          const nested = el("div","grid-nested")
          row.read = group(nested, clause, depth+1)
          row.append(nested)
          removable(list,row,nested.firstChild)
        } else {
          const line = el("div","filter-line")
          row.append(line)
          const ops = raw && typeof raw === "object" ? raw : {equals:raw}
          const [key, val] = Object.entries(ops)[0]
          const field = select(options,name,t("Field"))
          const op = select({},null,t("Compare"))
          let input
          function update() {
            const kind = filters[field.value]
            const choiceOpts = config.choices?.[field.value]
            const tests = {equals:t("is"),not:t("is not")}
            if (!choiceOpts && kind === "str") Object.assign(tests,{contains:t("Contains"), startsWith:t("Starts with"), endsWith:t("Ends with"),empty:t("Empty"),filled:t("Has value")})
            if (!choiceOpts && kind !== "bool") Object.assign(tests,{lt:"<",lte:"≤",gt:">",gte:"≥"})
            Object.assign(tests,{null:t("Is null"),present:t("Is not null")})
            op.replaceChildren(...Object.entries(tests).map(([k,v]) => new Option(v,k)))
            input?.remove()
            input = choiceOpts ? select(choiceOpts, null, t("Value")) :
              kind === "bool" ? select({true:t("Yes"),false:t("No")},null,t("Value")) :
              ["date","datetime"].includes(kind) ? datepicker(kind) :
              Object.assign(el("input","form-control form-control-sm"),{type:({int:"number",float:"number",Decimal:"number"})[kind] || "text",step:kind === "int" ? "1" : "any",placeholder:t("Value")})
            op.after(input)
            line.querySelector(".date-preset")?.remove()
            if (kind === "date") {
              const preset = select({exact:t("exact date"),today:t("Today"),yesterday:t("Yesterday"),tomorrow:t("Tomorrow")}, "exact", t("Pick date"))
              preset.classList.add("date-preset")
              preset.onchange = () => {
                if (preset.value === "exact") return input.querySelector("input").focus()
                const date = new Date()
                date.setDate(date.getDate() + {today:0,yesterday:-1,tomorrow:1}[preset.value])
                input.value = new Date(date - date.getTimezoneOffset()*60000).toISOString().slice(0,10)
                preset.value = "exact"
              }
              op.after(preset)
            }
          }
          line.append(field,op)
          update()
          const initial = val === null ? (key === "not" ? "present" : "null") : key
          if (name && (!Object.hasOwn(options,name) || Object.keys(clause).length > 1 || Object.keys(ops).length > 1 ||
              (val !== null && typeof val === "object") || ![...op.options].some(x => x.value === initial))) {
            line.textContent = JSON.stringify(clause)
            row.read = () => clause
          } else {
            op.value = initial
            // The datepicker connects only after the filter group is mounted.
            const control = input.querySelector("input") || input
            control.value = val ?? ""
            field.onchange = update
            op.onchange = () => input.hidden = ["null","present","empty","filled"].includes(op.value)
            op.onchange()
            row.read = () => {
              const k = field.value
              if (op.value === "empty" || op.value === "filled") return {[k]:{[op.value]:true}}
              if (input.hidden) return {[k]:{[op.value === "null" ? "equals" : "not"]:null}}
              if (!input.value) return
              return {[k]:{[op.value]:input.value}}
            }
          }
          if (name) active++
          removable(list,row,line)
        }
      }
      for (const clause of data.AND || data.OR || []) add(clause)
      return () => {
        const items = [...list.children].map(row => row.read()).filter(Boolean)
        return items.length ? {[logic]:items} : undefined
      }
    }
    const clauses = config.where.filter(c => c && Object.keys(c).length)
    const initial = clauses.length === 1 && Object.keys(clauses[0]).length === 1 && (clauses[0].AND || clauses[0].OR) ? clauses[0] : {AND:clauses}
    const root = editor("filter")
    const read = group(root,initial)
    root.append(menu("filter").querySelector(".grid-apply"))
    count("filter",active)
    controls("filter", () => JSON.stringify(read()), () => root.querySelector(".grid-conditions").replaceChildren())
  }


  const viewport = grid.querySelector(".grid-scroll")
  const body = grid.querySelector("tbody")
  const status = grid.querySelector("[data-status]")
  const next = grid.querySelector("[data-next]")
  const height = 34
  const rows = [], parents = [], mounted = new Map()
  const termOf = text => text.trim().normalize().toLowerCase()
  let term = "", matches = [], index = -1, timer
  let visible = [], loading, failed = false, start = -1, end = -1
  const offset = (Number(grid.dataset.page)-1)*Number(grid.dataset.size)
  let loaded = offset
  const bulk = grid.querySelector("[data-bulk]")
  const toggle = grid.querySelector("[data-select-all]")
  const selected = new Set()
  const total = Number(grid.dataset.total)
  // Across all pages, the set contains the unchecked exceptions.
  let across = false
  function syncSelection() {
    const count = across ? total - selected.size : selected.size
    toggle.checked = count > 0 && (across ? !selected.size : count === loaded - offset)
    toggle.indeterminate = count > 0 && !toggle.checked
    bulk.hidden = !count
    bulk.querySelector("[data-selected]").textContent = number.format(count)
    bulk.querySelector("[data-across]").hidden = across || !toggle.checked || count === total
    bulk.elements._ids.value = JSON.stringify([...selected])
    bulk.elements._all.value = across ? "1" : "0"
    for (const box of body.querySelectorAll("[data-select-row]"))
      box.checked = across !== selected.has(box.value)
  }
  if (bulk) {
    function choose(all, loaded) {
      across = all
      selected.clear()
      if (loaded) for (const row of rows) if (row.id) selected.add(row.id)
      syncSelection()
    }
    toggle.onchange = () => choose(false, toggle.checked)
    bulk.querySelector("[data-across]").onclick = () => choose(true)
    bulk.querySelector("[data-reset]").onclick = () => choose(false)
    body.addEventListener("change", ({target}) => {
      if (!target.matches("[data-select-row]")) return
      if (target.checked !== across) selected.add(target.value)
      else selected.delete(target.value)
      syncSelection()
    })
  }
  function append(source) {
    let continuation = rows.length > 0
    for (let row of source.querySelectorAll("tbody tr")) {
      if (row.hasAttribute("data-level")) {
        const level = Number(row.dataset.level)
        if (continuation && parents[level]?.textContent === row.textContent) continue
        document.adoptNode(row)
        parents.length = level
        row.parents = parents.slice()
        parents.push(row)
        const toggle = row.querySelector("button")
        toggle.style.paddingLeft = 12 + level * 22 + "px"
        toggle.onclick = async () => {
          row.collapsed = !row.collapsed
          toggle.setAttribute("aria-expanded", !row.collapsed)
          if (!row.collapsed && row.dataset.groupLazy && row.dataset.groupKey) {
            row.dataset.groupLazy = ""
            const url = new URL(location.href)
            url.searchParams.set("_expand_group", row.dataset.groupKey)
            const res = await fetch(url, {headers: {"HX-Request": "true"}})
            if (res.ok) {
              const payload = await res.json()
              const idx = rows.indexOf(row)
              const extra = (payload.rows || []).map(item => ({
                id: String(item.id),
                actions: "",
                url: null,
                modal: false,
                badges: {},
                values: Object.fromEntries(config.fields.map((f, i) => [f, String(item.cells[i] ?? "")])),
                parents: [...row.parents, row],
              }))
              rows.splice(idx + 1, 0, ...extra)
              loaded += extra.length
              status.textContent = number.format(loaded) + " / " + number.format(Number(grid.dataset.total))
            }
          }
          rebuild()
        }
      } else {
        const cells = [...row.querySelectorAll("[data-field]")]
        if (cells.length) {
          loaded++
          const record = cells[0].querySelector(".grid-record-link")
          row = {id:row.querySelector("[data-select-row]")?.value, actions:row.cells[0].innerHTML,
            url:record?.getAttribute("href"), modal:record?.hasAttribute("hx-get"),
            badges:Object.fromEntries(cells.filter(c => c.dataset.badge).map(c => [c.dataset.field, c.dataset.badge])),
            values:Object.fromEntries(cells.map(cell => [cell.dataset.field, cell.textContent]))}
        }
        row.parents = parents.slice()
      }
      continuation = false
      rows.push(row)
      if (!row.parents.some(p => p.collapsed)) visible.push(row)
    }
    if (bulk) syncSelection()
    status.textContent = number.format(loaded) + " / " + number.format(Number(grid.dataset.total))
  }
  function rebuild() {
    visible = rows.filter(row => !row.parents.some(p => p.collapsed))
    start = -1
    draw()
  }
  grid.recordNeighbors = async url => {
    const index = visible.findIndex(row => row.url === url)
    if (index < 0) return []
    const previous = visible.slice(0, index).findLast(row => row.url)
    let following = visible.slice(index + 1).find(row => row.url)
    while (!following && next && !next.hidden && !failed && grid.isConnected) {
      const start = visible.length
      await load()
      following = visible.slice(start).find(row => row.url)
    }
    return [previous?.url, following?.url]
  }
  async function load() {
    if (loading) return loading
    if (!next || next.hidden || failed || !grid.isConnected) return
    status.textContent = t("Loading…")
    loading = (async () => {
      try {
        const response = await fetch(next.href, {headers:{"HX-Request":"true"}})
        const page = new DOMParser().parseFromString(await response.text(),"text/html").querySelector("obox-view")
        if (!response.ok || !page) throw Error()
        if (!grid.isConnected) return
        append(page)
        const link = page.querySelector("[data-next]")
        if (link) next.href = link.href
        else next.hidden = true
      } catch {
        failed = true
        status.textContent = t("Load failed")
        next.textContent = t("Retry")
      } finally {
        loading = null
        draw()
      }
    })()
    return loading
  }
  function spacer(size) {
    const row = el("tr","grid-space")
    row.style.height = size * height + "px"
    return row
  }
  function render(row) {
    if (!row.values) return row
    if (mounted.has(row)) return mounted.get(row)
    const node = el("tr")
    const actions = node.insertCell()
    actions.className = "grid-actions"
    actions.innerHTML = row.actions
    if (row.id) actions.querySelector("input").checked = across !== selected.has(row.id)
    order.forEach(key => {
      const value = row.values[key]
      const badge = row.badges?.[key]
      const cell = node.insertCell()
      cell.dataset.field = key
      cell.title = value
      if (badge) cell.dataset.badge = badge
      if (key === fields[0] && row.url) cell.append(recordLink(row, key))
      else if (badge) cell.append(badgeNode(value, badge))
      else cell.textContent = value
      if (term && termOf(value).includes(term)) cell.classList.add("grid-match")
    })
    mounted.set(row,node)
    return node
  }
  function badgeNode(text, color) {
    const span = el("span", "badge rounded-pill bg-" + color + " text-white")
    span.textContent = text
    return span
  }
  function recordLink(row, key) {
    const record = Object.assign(el("a", "grid-record-link"), {href:row.url})
    const badge = row.badges?.[key]
    if (badge) record.append(badgeNode(row.values[key], badge))
    else record.textContent = row.values[key]
    if (row.modal) {
      record.setAttribute("hx-get", row.url)
      record.setAttribute("hx-target", "#modal")
    }
    return record
  }
  function draw() {
    const top = Math.floor(viewport.scrollTop / height)
    const bottom = top + Math.ceil(viewport.clientHeight / height)
    const first = Math.max(0,top-6), last = Math.min(visible.length,bottom+6)
    if (first !== start || last !== end) {
      start = first
      end = last
      const windowRows = visible.slice(first,last)
      for (const row of mounted.keys()) if (!windowRows.includes(row)) mounted.delete(row)
      body.replaceChildren(spacer(first), ...windowRows.map(render), spacer(visible.length-last))
      const current = matches[index]
      if (current) mounted.get(current.row)?.cells[current.i+1].classList.add("grid-current")
      columns(body)
      htmx.process(body)
    }
    if (bottom + 4 >= visible.length && viewport.clientHeight) load()
  }
  if (next) next.onclick = e => {
    e.preventDefault()
    failed = false
    load()
  }
  append(grid)
  viewport.onscroll = draw
  const resizeObserver = new ResizeObserver(draw)
  resizeObserver.observe(viewport)
  observers.push(resizeObserver)
  draw()

  const find = Object.assign(el("input","form-control form-control-sm"),{type:"search",placeholder:t("Find in grid…")})
  find.setAttribute("aria-label", find.placeholder)
  const result = el("span")
  result.setAttribute("aria-live", "polite")
  function step(delta) {
    body.querySelector(".grid-current")?.classList.remove("grid-current")
    if (!matches.length) {
      result.textContent = "0/0"
      return
    }
    index = (index + delta + matches.length) % matches.length
    const {row,i} = matches[index]
    for (const parent of row.parents) {
      parent.collapsed = false
      parent.querySelector("button").setAttribute("aria-expanded",true)
    }
    rebuild()
    viewport.scrollTop = Math.max(0, visible.indexOf(row)*height - viewport.clientHeight/2)
    draw()
    mounted.get(row)?.cells[i+1].scrollIntoView({block:"nearest",inline:"nearest"})
    result.textContent = number.format(index+1) + "/" + number.format(matches.length)
  }
  find.oninput = () => {
    clearTimeout(timer)
    matches = []
    index = -1
    term = termOf(find.value)
    mounted.clear()
    rebuild()
    result.textContent = term ? t("Searching…") : ""
    if (!term) return
    const query = term
    timer = setTimeout(async () => {
      while (next && !next.hidden && !failed && grid.isConnected && query === term) await load()
      if (!grid.isConnected || query !== term) return
      if (failed) return result.textContent = t("Search incomplete")
      matches = []
      for (const row of rows) if (row.values) order.forEach((key,i) => {
        if (!hidden.has(key) && termOf(row.values[key]).includes(term)) matches.push({row,i})
      })
      step(1)
    },250)
  }
  find.onkeydown = e => {if (e.key === "Enter") step(e.shiftKey ? -1 : 1)}
  editor("find").append(find,result,button(t("Previous result"), () => step(-1), "ti-arrow-up", true),
    button(t("Next result"), () => step(1), "ti-arrow-down", true),
    button(t("Close"), () => {
      find.value = ""
      find.oninput()
      menu("find").open = false
      menu("find").querySelector("summary").focus()
    }, "ti-x", true))
  if (form) {
    form.hidden = !form.elements.q.value
    const toggle = button(form.elements.q.placeholder, () => {
      form.hidden = !form.hidden
      toggle.setAttribute("aria-expanded", !form.hidden)
      if (!form.hidden) form.elements.q.focus()
    })
    toggle.setAttribute("aria-expanded", !form.hidden)
    result.after(toggle)
  }
  choices.addEventListener("change", find.oninput)
  return () => observers.forEach(o => o.disconnect())
}

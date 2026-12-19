customElements.define("obox-view", class extends HTMLElement {
  connectedCallback() {
    if (!this.ready) {
      this.ready = true
      queueMicrotask(() => setupView(this))
    }
  }
})

function setupView(grid) {
  const views = grid.querySelector("#grid-views")
  if (views) {
    const toggle = grid.querySelector(".grid-toggle")
    const setOpen = open => {
      views.hidden = !open
      toggle.setAttribute("aria-expanded", open)
    }
    const wide = window.innerWidth > 820
    let open = wide
    try { open = wide && sessionStorage.getItem("obox.views") !== "closed" } catch {}
    setOpen(open)
    toggle.onclick = () => {
      setOpen(views.hidden)
      if (wide) {
        try { sessionStorage.setItem("obox.views", views.hidden ? "closed" : "open") } catch {}
      }
    }
    views.querySelector("input").oninput = e => {
      const term = e.target.value.trim().toLowerCase()
      for (const link of views.querySelectorAll("a")) link.hidden = !link.textContent.toLowerCase().includes(term)
    }
  }
  if (grid.dataset.config) setupGrid(grid)
}

function setupGrid(grid) {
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
  const form = grid.querySelector("form")
  if (form) form.onsubmit = e => {
    e.preventDefault()
    apply("q", form.elements.q.value.trim() || null)
  }
  grid.addEventListener("keydown", e => {
    if (e.key === "Escape") e.target.closest("details")?.removeAttribute("open")
  })
  for (const item of grid.querySelectorAll("details")) item.ontoggle = () => {
    if (!item.open) return
    const close = e => {
      if (!item.contains(e.target)) item.open = false
    }
    document.addEventListener("pointerdown", close)
    item.addEventListener("toggle", () => document.removeEventListener("pointerdown", close), {once:true})
    item.querySelector("input")?.focus()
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
  const choices = editor("fields")
  const fieldList = el("div")
  const heads = new Map([...grid.querySelectorAll("thead [data-field]")].map(th => [th.dataset.field,th]))
  const hidden = new Set()
  let order = fields
  try {
    const saved = JSON.parse(localStorage.getItem(orderPref) || "[]")
    order = [...new Set([...saved, ...fields])].filter(key => fields.includes(key))
    for (const key of JSON.parse(localStorage.getItem(pref) || "[]")) if (fields.includes(key)) hidden.add(key)
  } catch {}
  function arrange() {
    grid.querySelector("thead tr").append(...order.map(k => heads.get(k)))
  }
  arrange()
  function columns(root) {
    for (const cell of root.querySelectorAll("[data-field]")) cell.hidden = hidden.has(cell.dataset.field)
  }
  function sync() {
    count("fields", hidden.size)
    for (const box of choices.querySelectorAll("input[type=checkbox]")) box.checked = !hidden.has(box.value)
    columns(grid)
    try { localStorage.setItem(pref, JSON.stringify([...hidden])) } catch {}
  }
  const lookup = Object.assign(el("input", "form-control form-control-sm"), {placeholder:t("Search columns")})
  lookup.oninput = () => {
    for (const item of fieldList.children) item.hidden = !item.textContent.toLowerCase().includes(lookup.value.toLowerCase())
  }
  choices.append(lookup,fieldList)
  for (const key of order) {
    const row = el("div","grid-rule")
    row.dataset.key = key
    const label = el("label")
    const box = Object.assign(el("input", "form-check-input me-2"), {type:"checkbox", value:key})
    box.onchange = () => {
      if (box.checked) hidden.delete(key)
      else hidden.add(key)
      sync()
    }
    label.append(box, labels[key])
    row.append(label,grip(row))
    fieldList.append(row)
  }
  choices.append(button(t("Show all"), () => {hidden.clear(); sync(); find.oninput()}),
    button(t("Hide all"), () => {fields.forEach(k => hidden.add(k)); sync(); find.oninput()}))
  sync()

  function controls(key, read, clear) {
    menu(key).querySelector("[data-clear]").onclick = clear
    menu(key).querySelector("[data-apply]").onclick = () => apply(key === "filter" ? "where" : key, read())
  }
  function removable(list, row) {
    row.append(button(t("Remove"), () => row.remove(), "ti-trash", true), grip(row))
    list.append(row)
  }
  for (const key of ["sort","group"]) {
    const list = el("div")
    const keys = key === "sort" ? fields : Object.keys(labels)
    const options = Object.fromEntries(keys.map(k => [k, labels[k]]))
    const selected = () => [...list.children].map(row => row.firstChild.value)
    function add(order) {
      const name = order?.replace(/^-/, "") ?? keys.find(k => !selected().includes(k))
      if (!name) return
      const row = el("div","grid-rule")
      const field = select(options, name, t("Field"))
      field.onfocus = () => {
        for (const opt of field.options) opt.disabled = opt.value !== field.value && selected().includes(opt.value)
      }
      row.append(field, select({"asc":t("Ascending"),desc:t("Descending")}, order?.startsWith("-") ? "desc" : "asc", t("Order")))
      removable(list,row)
    }
    const orders = config[key].filter(k => keys.includes(k.replace(/^-/, "")))
    orders.forEach(add)
    count(key, orders.length)
    editor(key).append(list,button(t("Add field"), () => add(), "ti-plus"))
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
      const join = select({AND:t("All conditions"), OR:t("Any condition")}, data.OR ? "OR" : "AND", t("Combine"))
      const list = el("div")
      function add(clause = {}) {
        const row = el("div","grid-rule")
        const [name, raw] = Object.entries(clause || {})[0] || []
        if ((name === "AND" || name === "OR") && Object.keys(clause).length === 1) {
          const nested = el("div","grid-nested")
          row.read = group(nested, clause, depth+1)
          row.append(nested)
        } else {
          const ops = raw && typeof raw === "object" ? raw : {equals:raw}
          const [key, val] = Object.entries(ops)[0]
          const field = select(options,name,t("Field"))
          const op = select({},null,t("Compare"))
          let input
          function update() {
            const kind = filters[field.value]
            const tests = {equals:t("Equals"),not:t("Not equal")}
            if (kind === "str") Object.assign(tests,{contains:t("Contains"), startsWith:t("Starts with"), endsWith:t("Ends with"),empty:t("Empty"),filled:t("Has value")})
            if (kind !== "bool") Object.assign(tests,{lt:"<",lte:"≤",gt:">",gte:"≥"})
            Object.assign(tests,{null:t("Is null"),present:t("Is not null")})
            op.replaceChildren(...Object.entries(tests).map(([k,v]) => new Option(v,k)))
            input?.remove()
            input = kind === "bool" ? select({true:t("Yes"),false:t("No")},null,t("Value")) :
              ["date","datetime"].includes(kind) ? datepicker(kind) :
              Object.assign(el("input","form-control form-control-sm"),{type:({int:"number",float:"number",Decimal:"number"})[kind] || "text",step:kind === "int" ? "1" : "any",placeholder:t("Value")})
            op.after(input)
          }
          row.append(field,op)
          update()
          const initial = val === null ? (key === "not" ? "present" : "null") : key
          if (name && (!Object.hasOwn(options,name) || Object.keys(clause).length > 1 || Object.keys(ops).length > 1 ||
              (val !== null && typeof val === "object") || ![...op.options].some(x => x.value === initial))) {
            row.textContent = JSON.stringify(clause)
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
        }
        removable(list,row)
      }
      root.append(join,list,button(t("Condition"), () => add(), "ti-plus"))
      if (depth < 3) root.append(button(t("Condition group"), () => add({OR:[{}]}), "ti-plus"))
      for (const clause of data.AND || data.OR || []) add(clause)
      return () => {
        const items = [...list.children].map(row => row.read()).filter(Boolean)
        return items.length ? {[join.value]:items} : undefined
      }
    }
    const clauses = config.where.filter(c => c && Object.keys(c).length)
    const initial = clauses.length === 1 && Object.keys(clauses[0]).length === 1 && (clauses[0].AND || clauses[0].OR) ? clauses[0] : {AND:clauses}
    const root = editor("filter")
    const read = group(root,initial)
    count("filter",active)
    controls("filter", () => JSON.stringify(read()), () => root.querySelector("div").replaceChildren())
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
        row.firstElementChild.firstElementChild.onclick = () => {
          row.collapsed = !row.collapsed
          row.querySelector("button").setAttribute("aria-expanded", !row.collapsed)
          rebuild()
        }
      } else {
        const cells = [...row.querySelectorAll("[data-field]")]
        if (cells.length) {
          loaded++
          const record = cells[0].querySelector(".grid-record-link")
          row = {id:row.querySelector("[data-select-row]")?.value, actions:row.cells[0].innerHTML,
            url:record?.getAttribute("href"), modal:record?.hasAttribute("hx-get"),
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
      const cell = node.insertCell()
      cell.dataset.field = key
      cell.title = value
      if (key === fields[0] && row.url) cell.append(recordLink(row, key))
      else cell.textContent = value
      if (term && termOf(value).includes(term)) cell.classList.add("grid-match")
    })
    mounted.set(row,node)
    return node
  }
  function recordLink(row, key) {
    const record = Object.assign(el("a", "grid-record-link"), {
      href:row.url, textContent:row.values[key],
    })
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
  new ResizeObserver(draw).observe(viewport)
  draw()

  const find = Object.assign(el("input","form-control form-control-sm"),{type:"search",placeholder:t("Search visible columns")})
  const result = el("span")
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
    button(t("Next result"), () => step(1), "ti-arrow-down", true))
  choices.addEventListener("change", find.oninput)
}

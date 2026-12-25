customElements.define("obox-attachments", class extends HTMLElement {
  connectedCallback() {
    const list = this.querySelector(".file-list")
    const input = this.querySelector("input[type=file]")
    const cards = () => [...list.children]
    const more = this.querySelector(".file-more")
    const update = (expanded = more?.ariaExpanded === "true") => {
      if (!more) return
      const limit = Math.max(0, Number(more.dataset.count))
      const extra = list.childElementCount - limit
      more.hidden = extra <= 0
      if (more.hidden) expanded = false
      more.ariaExpanded = String(expanded)
      if (!more.hidden) more.textContent = expanded ? more.dataset.less : `+${extra} ${more.dataset.more}`
      cards().forEach((card, i) => { card.hidden = !expanded && i >= limit })
    }
    if (more) more.onclick = () => update(more.ariaExpanded !== "true")
    update()
    const sync = () => {
      update()
      const transfer = new DataTransfer()
      for (const card of cards()) if (card.file) transfer.items.add(card.file)
      input.files = transfer.files
    }
    if (input) {
      const attach = this.querySelector("[data-attach]")
      const addFiles = files => {
        for (const file of files) {
          const card = this.querySelector("template").content.firstElementChild.cloneNode(true)
          card.file = file
          const url = URL.createObjectURL(file)
          for (const link of card.querySelectorAll("a")) link.href = url
          this.setName(card, file.name)
          if (/\.(png|jpe?g|webp)$/i.test(file.name)) card.querySelector("img").src = url
          else card.querySelector(".file-image").remove()
          list.append(card)
        }
        sync()
        attach.classList.toggle("file-dropzone", !cards().length)
      }
      attach.onclick = () => input.click()
      input.onchange = () => addFiles(input.files)
      input.oncancel = sync
      attach.ondragover = e => {
        if (!e.dataTransfer.types.includes("Files")) return
        e.preventDefault()
        attach.classList.add("is-drop-target")
      }
      attach.ondragleave = e => {
        if (!attach.contains(e.relatedTarget)) attach.classList.remove("is-drop-target")
      }
      attach.ondrop = e => {
        if (!e.dataTransfer.files.length) return
        e.preventDefault()
        attach.classList.remove("is-drop-target")
        addFiles(e.dataTransfer.files)
      }
      attach.classList.toggle("file-dropzone", !cards().length)
    }
    list.onclick = e => {
      const button = e.target.closest("button")
      if (!button) return
      const card = button.closest(".file-card")
      if (button.matches(".file-image")) {
        const dialog = document.getElementById("image-preview")
        const img = dialog.querySelector("img")
        img.src = button.firstElementChild.src
        img.alt = dialog.lastElementChild.textContent = card.querySelector("a").download
        dialog.onclick = event => {
          if (event.target !== img) dialog.close()
        }
        dialog.onclose = () => img.removeAttribute("src")
        dialog.showModal()
      } else if (button.matches("[data-remove]")) {
        if (card.file) URL.revokeObjectURL(card.querySelector("a").href)
        else {
          const id = card.querySelector("input")
          id.name = input.name + "-remove"
          this.append(id)
        }
        card.remove()
        sync()
        this.querySelector("[data-attach]").classList.toggle("file-dropzone", !cards().length)
      } else if (button.matches("[data-rename]")) {
        const link = card.querySelector("a")
        const name = link.download
        const dot = name.lastIndexOf(".")
        const edit = document.createElement("input")
        edit.className = "form-control form-control-sm"
        edit.setAttribute("aria-label", button.title)
        edit.value = dot > 0 ? name.slice(0, dot) : name
        link.hidden = true
        link.after(edit)
        edit.select()
        edit.onkeydown = event => {
          if (!["Enter", "Escape"].includes(event.key)) return
          event.preventDefault()
          if (event.key === "Escape") edit.value = ""
          edit.blur()
        }
        edit.onblur = () => {
          const stem = edit.value.trim().replace(/[\\/]/g, "_")
          if (stem) {
            this.setName(card, stem + (dot > 0 ? name.slice(dot) : ""))
            sync()
          }
          edit.remove()
          link.hidden = false
        }
      }
    }
    let dragged
    list.onkeydown = e => {
      if (!e.target.matches("button[draggable]")) return
      const card = e.target.closest(".file-card")
      if (["ArrowLeft", "ArrowUp"].includes(e.key)) card.previousElementSibling?.before(card)
      else if (["ArrowRight", "ArrowDown"].includes(e.key)) {
        if (!card.nextElementSibling?.hidden) card.nextElementSibling?.after(card)
      }
      else return
      e.preventDefault()
      e.target.focus()
      sync()
    }
    list.ondragstart = e => {
      const handle = e.target.closest("button[draggable]")
      if (!handle) return
      dragged = handle.closest(".file-card")
      dragged.classList.add("is-dragging")
      e.dataTransfer.setData("text/plain", dragged.querySelector("a").download)
      e.dataTransfer.setDragImage(dragged, 20, 20)
    }
    list.ondragover = e => {
      if (!dragged) return
      e.preventDefault()
      const target = e.target.closest(".file-card")
      if (!target || target === dragged) return
      const rect = target.getBoundingClientRect()
      const draggedRect = dragged.getBoundingClientRect()
      const sameRow = Math.abs(rect.top - draggedRect.top) < rect.height / 2
      const after = sameRow
        ? e.clientX > rect.left + rect.width / 2
        : e.clientY > rect.top + rect.height / 2
      list.querySelector(".is-drop-target")?.classList.remove("is-drop-target")
      target.classList.add("is-drop-target")
      if (after && target.nextElementSibling !== dragged) {
        target.after(dragged)
        sync()
      } else if (!after && target.previousElementSibling !== dragged) {
        target.before(dragged)
        sync()
      }
    }
    list.ondragend = () => {
      dragged?.classList.remove("is-dragging")
      list.querySelector(".is-drop-target")?.classList.remove("is-drop-target")
      dragged = null
      sync()
    }
    list.ondrop = e => {
      if (!dragged) return
      e.preventDefault()
      sync()
    }
  }

  setName(card, name) {
    const link = card.querySelector("a")
    link.title = link.textContent = name
    for (const a of card.querySelectorAll("a")) a.download = name
    if (card.file && card.file.name !== name) card.file = new File([card.file], name, card.file)
    if (!card.file) card.querySelector("[data-filename]").value = name
  }

  disconnectedCallback() {
    for (const card of this.querySelectorAll(".file-card")) {
      if (card.file) URL.revokeObjectURL(card.querySelector("a").href)
    }
  }
})

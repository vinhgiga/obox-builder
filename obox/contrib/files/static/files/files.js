import { fileUrl, uploadFile } from "./upload.js";

const previewTypes = new Set([
  "image/jpeg", "image/png", "image/gif", "image/webp", "image/avif", "video/mp4", "video/webm",
]);

function storage(key, value) {
  try {
    if (value === undefined) return sessionStorage.getItem(key);
    if (value === null) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, value);
  } catch {
    // The current upload can still resume while the widget stays open.
  }
}

class OboxAttachments extends HTMLElement {
  connectedCallback() {
    if (this.list) return;
    this.files = JSON.parse(this.dataset.files);
    this.urls = JSON.parse(this.dataset.urls);
    this.labels = JSON.parse(this.dataset.labels);
    this.maximum = JSON.parse(this.dataset.max);
    this.list = this.querySelector("[data-files-list]");
    this.picker = this.querySelector("[data-pick]");
    this.progress = this.querySelector("[data-progress]");
    this.error = this.querySelector("[data-error]");
    this.ids = this.querySelector("[data-ids]");
    this.form = this.closest("form");
    this.picker.addEventListener("change", () => this.uploadSelection());
    this.render();
  }

  async request(path, options = {}) {
    const csrf = this.form.querySelector('[name="_csrf"]').value;
    const response = await fetch(path, {
      ...options,
      cache: "no-store",
      headers: { "X-CSRF-Token": csrf, ...options.headers },
    });
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(data.error?.message ?? this.labels.failed);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  showError(message = "") {
    this.error.textContent = message;
    this.error.hidden = !message;
  }

  fileUrl(action, id) {
    return fileUrl(this.urls[action], id);
  }

  async upload(file) {
    const base = this.dataset.url;
    const key = JSON.stringify(["obox-upload", this.dataset.actor, base, this.dataset.record,
      file.name, file.size, file.lastModified]);
    this.progress.max = file.size;
    const state = await uploadFile(file, {
      urls: this.urls,
      request: (url, options) => this.request(url, options),
      recordId: this.dataset.record || null,
      uploadId: storage(key),
      onUploadId: (id) => storage(key, id),
      onProgress: (offset) => { this.progress.value = offset; },
      failedMessage: this.labels.failed,
    });
    storage(key, null);
    return { ...state, download: true };
  }

  async uploadSelection() {
    const files = [...this.picker.files];
    this.picker.value = "";
    if (!files.length || this.busy) return;
    if (this.maximum !== null && this.files.length + files.length > this.maximum) {
      this.showError(this.labels.maximum);
      return;
    }
    this.showError();
    this.busy = true;
    this.picker.disabled = true;
    this.progress.hidden = false;
    try {
      for (const file of files) {
        this.files.push(await this.upload(file));
        this.render();
      }
    } catch (error) {
      this.showError(error.status && error.status < 500 ? error.message : this.labels.failed);
    } finally {
      this.busy = false;
      this.picker.disabled = false;
      this.progress.hidden = true;
    }
  }

  async rename(file, path) {
    const filename = window.prompt(this.labels.name, file.filename);
    if (!filename || filename === file.filename) return;
    try {
      const saved = await this.request(path, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename }),
      });
      file.filename = saved.filename;
      this.showError();
      this.render();
    } catch (error) {
      this.showError(error.message);
    }
  }

  move(index, target) {
    this.files.splice(target, 0, this.files.splice(index, 1)[0]);
    this.render();
    this.list.children[target].querySelector("button:not(:disabled)")?.focus();
  }

  button(label, action, disabled = false) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-sm";
    button.textContent = label;
    button.disabled = disabled;
    button.addEventListener("click", action);
    return button;
  }

  render() {
    this.ids.value = JSON.stringify(this.files.map((file) => file.id));
    this.list.replaceChildren(...this.files.map((file, index) => {
      const row = document.createElement("li");
      row.className = "border rounded p-2 d-flex align-items-center gap-2 flex-wrap";
      const path = this.fileUrl("download", file.id);
      if (file.download && previewTypes.has(file.contentType)) {
        const video = file.contentType.startsWith("video/");
        const preview = document.createElement(video ? "video" : "img");
        preview.src = `${path}?preview=1`;
        preview.width = 120;
        if (video) {
          preview.controls = true;
          preview.preload = "none";
          preview.setAttribute("aria-label", file.filename);
        } else {
          preview.alt = file.filename;
          preview.loading = "lazy";
        }
        row.append(preview);
      }
      const name = document.createElement(file.download ? "a" : "span");
      name.textContent = file.filename;
      name.className = "me-auto";
      if (file.download) {
        name.href = path;
        name.setAttribute("hx-boost", "false");
      }
      row.append(name,
        this.button(this.labels.rename, () => this.rename(file, this.fileUrl("rename", file.id))),
        this.button(this.labels.up, () => this.move(index, index - 1), index === 0),
        this.button(this.labels.down, () => this.move(index, index + 1), index === this.files.length - 1),
        this.button(this.labels.remove, () => {
          this.files.splice(index, 1);
          this.render();
        }),
      );
      return row;
    }));
  }
}

customElements.define("obox-attachments", OboxAttachments);
document.addEventListener("submit", (event) => {
  for (const widget of event.target.querySelectorAll("obox-attachments")) {
    if (widget.busy) {
      event.preventDefault();
      event.stopPropagation();
      widget.showError(widget.labels.wait);
      break;
    }
  }
}, true);

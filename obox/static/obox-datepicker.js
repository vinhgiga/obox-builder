const datePattern = /^\d{4}-\d{2}-\d{2}$/;
const timePattern = /^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,6})?)?$/;
let openPicker;

function validDay(value) {
  if (!datePattern.test(value) || value.startsWith("0000")) return false;
  const date = new Date(value + "T00:00:00Z");
  return !Number.isNaN(+date) && date.toISOString().slice(0, 10) === value;
}

class OboxDatepicker extends HTMLElement {
  connectedCallback() {
    if (!this.input) {
      this.input = this.querySelector("input");
      this.trigger = this.querySelector("[data-date-toggle]");
      this.calendarElement = this.querySelector("[data-date-calendar]");
      this.popup = this.querySelector(".date-picker-popover");
      this.placeholder = this.input.placeholder;
      this.input.addEventListener("input", () => this.validate());
      this.addEventListener("click", (event) => {
        if (!this.popup || this.trigger?.hidden || this.popup.contains(event.target)) return;
        if (this.popup.hidden) this.open();
        else this.close();
      });
    }
    this.setKind(this.dataset.dateKind);
  }

  disconnectedCallback() {
    this.dispose();
  }

  dispose() {
    this.close();
    this.picker?.destroy();
    this.picker = null;
    this.calendarElement = this.querySelector("[data-date-calendar]");
    if (this.calendarElement) this.calendarElement.hidden = true;
  }

  get withTime() {
    return this.dataset.dateKind === "datetime-local";
  }

  get value() {
    const value = this.input.value;
    if (!this.dataset.dateKind) return value;
    const day = value.slice(0, 10);
    if (!validDay(day)) return "";
    if (!this.withTime) return value === day ? day : "";
    const time = value.slice(11);
    return /[T ]/.test(value[10] ?? "") && timePattern.test(time) ? `${day}T${time}` : "";
  }

  set value(value) {
    this.input.value = value ?? "";
    this.validate();
  }

  setKind(kind) {
    if (this.dataset.dateKind !== kind) {
      this.dispose();
      this.dataset.dateKind = kind;
      if (kind && !this.value) this.input.value = "";
    }
    this.input.placeholder = kind ? this.withTime ? "YYYY-MM-DD HH:MM" : this.dataset.placeholder || "YYYY-MM-DD" : this.placeholder;
    this.validate();
    if (!this.trigger) return;
    this.trigger.hidden = !kind || !window.VanillaCalendarPro?.Calendar;
  }

  validate() {
    const error = this.withTime ? this.dataset.invalidDatetime : this.dataset.invalidDate;
    this.input.setCustomValidity(this.input.value && !this.value ? error : "");
  }

  sync() {
    const day = this.input.value.slice(0, 10);
    const selected = validDay(day);
    const [year, month] = day.split("-").map(Number);
    this.picker.set({
      selectedDates: selected ? [day] : [],
      selectedYear: selected ? year : undefined,
      selectedMonth: selected ? month - 1 : undefined,
      selectedTime: this.value.split("T")[1]?.slice(0, 5) ?? "00:00",
    });
  }

  open() {
    if (openPicker && openPicker !== this) openPicker.close();
    this.popup.hidden = false;
    this.trigger.setAttribute("aria-expanded", "true");
    openPicker = this;
    if (!this.picker) {
      this.picker = new window.VanillaCalendarPro.Calendar(this.calendarElement, {
        locale: document.documentElement.lang || "default",
        firstWeekday: (Number(this.dataset.weekStart) + 1) % 7,
        selectionTimeMode: this.withTime ? 24 : false,
        styles: { calendar: "vc obox-calendar" },
        onClickDate: (calendar) => {
          const { selectedDates, selectedTime } = calendar.context;
          if (selectedDates[0]) this.writeDate(selectedDates[0], selectedTime);
          if (!this.withTime) this.close();
        },
        onChangeTime: (calendar, event, invalid) => {
          const { selectedDates, selectedTime } = calendar.context;
          if (!invalid && selectedDates[0]) this.writeDate(selectedDates[0], selectedTime);
        },
      });
      this.picker.init();
    }
    this.sync();
    this.position();
  }

  position() {
    this.popup.style.position = "fixed";
    this.popup.style.inset = "auto";
    const anchor = this.getBoundingClientRect();
    const popup = this.popup.getBoundingClientRect();
    const margin = 8;
    const below = anchor.bottom + popup.height + 4 <= innerHeight - margin;
    const top = below ? anchor.bottom + 4 : Math.max(margin, anchor.top - popup.height - 4);
    const left = Math.max(margin, Math.min(anchor.left, innerWidth - popup.width - margin));
    this.popup.style.top = `${top}px`;
    this.popup.style.left = `${left}px`;
  }

  close(focus = false) {
    if (this.popup) this.popup.hidden = true;
    this.popup?.style.removeProperty("position");
    this.popup?.style.removeProperty("inset");
    this.popup?.style.removeProperty("top");
    this.popup?.style.removeProperty("left");
    this.trigger?.setAttribute("aria-expanded", "false");
    if (openPicker === this) openPicker = null;
    if (focus) this.trigger?.focus();
  }

  writeDate(day, time) {
    let value = day ?? "";
    if (day && this.withTime) {
      const currentTime = this.value.split("T")[1];
      const minutes = time ?? "00:00";
      value += "T" + (currentTime?.startsWith(minutes) ? currentTime : minutes);
    }
    if (this.input.value === value) return;
    this.input.value = value;
    this.input.dispatchEvent(new Event("input", { bubbles: true }));
    this.input.dispatchEvent(new Event("change", { bubbles: true }));
  }
}

customElements.define("obox-datepicker", OboxDatepicker);

document.addEventListener("click", (event) => {
  if (openPicker && !event.composedPath().includes(openPicker)) openPicker.close();
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && openPicker) {
    event.preventDefault();
    openPicker.close(true);
  }
});

document.addEventListener("scroll", () => openPicker?.position(), true);
window.addEventListener("resize", () => openPicker?.position());

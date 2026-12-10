const datePattern = /^\d{4}-\d{2}-\d{2}$/;
const timePattern = /^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,6})?)?$/;
let openPicker;

export function calendarOwner(path) {
  return path.includes(openPicker?.picker.calendar.context.mainElement) ? openPicker : null;
}

function validDay(value) {
  if (!datePattern.test(value) || value.startsWith("0000")) return false;
  const date = new Date(value + "T00:00:00Z");
  return !Number.isNaN(+date) && date.toISOString().slice(0, 10) === value;
}

class OboxDatepicker extends HTMLElement {
  connectedCallback() {
    if (!this.input) {
      this.input = this.querySelector("input");
      this.placeholder = this.input.placeholder;
      this.input.addEventListener("input", () => this.validate());
      this.addEventListener("shown.bs.datepicker", () => {
        openPicker = this;
        // The first show must mount the popup before the calendar state is updated.
        this.sync();
      });
      this.addEventListener("hidden.bs.datepicker", () => {
        if (openPicker === this) openPicker = null;
      });
      this.addEventListener("change.bs.datepicker", (event) => {
        this.writeDate(event.dates[0], this.picker.calendar.context.selectedTime);
      });
    }
    this.setKind(this.dataset.dateKind);
  }

  disconnectedCallback() {
    this.dispose();
  }

  dispose() {
    if (!this.picker) return;
    if (openPicker === this) openPicker = null;
    this.picker.dispose();
    this.picker = null;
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

  setKind(kind) {
    if (this.dataset.dateKind !== kind) {
      this.dispose();
      this.dataset.dateKind = kind;
      if (kind && !this.value) this.input.value = "";
    }
    this.input.placeholder = kind ? this.withTime ? "YYYY-MM-DD HH:MM" : "YYYY-MM-DD" : this.placeholder;
    this.validate();
    const trigger = this.querySelector("[data-date-toggle]");
    if (!trigger) return;
    trigger.hidden = !kind || !window.VanillaCalendarPro || !window.tabler?.Datepicker;
    if (trigger.hidden) {
      delete trigger.dataset.bsToggle;
    } else if (!this.picker) {
      this.picker = new window.tabler.Datepicker(trigger, {
        displayElement: false,
        positionElement: this,
        placement: "auto",
        locale: document.documentElement.lang || "default",
        firstWeekday: (Number(this.dataset.weekStart) + 1) % 7,
        dateMin: "0001-01-01",
        dateMax: "9999-12-31",
        vcpOptions: {
          styles: { calendar: "vc obox-calendar" },
          selectionTimeMode: this.withTime ? 24 : false,
          onChangeTime: (calendar, event, invalid) => {
            const { selectedDates, selectedTime } = calendar.context;
            if (!invalid && selectedDates[0]) this.writeDate(selectedDates[0], selectedTime);
          },
        },
      });
      trigger.dataset.bsToggle = "datepicker";
    }
  }

  validate() {
    const error = this.withTime ? this.dataset.invalidDatetime : this.dataset.invalidDate;
    this.input.setCustomValidity(this.input.value && !this.value ? error : "");
  }

  sync() {
    const day = this.input.value.slice(0, 10);
    const selected = validDay(day);
    const [year, month] = day.split("-").map(Number);
    this.picker.calendar.set({
      selectedDates: selected ? [day] : [],
      selectedYear: selected ? year : undefined,
      selectedMonth: selected ? month - 1 : undefined,
      selectedTime: this.value.split("T")[1]?.slice(0, 5) ?? "00:00",
    });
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

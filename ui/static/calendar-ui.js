"use strict";

/** Shared month-navigable sighting calendar (America/New_York day keys). */
(function (global) {
  const MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
  ];

  function monthKey(year, month) {
    return `${year}-${String(month).padStart(2, "0")}`;
  }

  function buildMonths(calendar) {
    const days = (calendar && calendar.days) || [];
    if (calendar && calendar.months && calendar.months.length) {
      return calendar.months.map((m) => ({
        year: Number(m.year),
        month: Number(m.month),
        label: m.label || `${MONTH_NAMES[Number(m.month) - 1]} ${m.year}`,
      }));
    }
    if (!days.length) return [];
    const start = days[0].date;
    const end = days[days.length - 1].date;
    let y = Number(start.slice(0, 4));
    let m = Number(start.slice(5, 7));
    const endY = Number(end.slice(0, 4));
    const endM = Number(end.slice(5, 7));
    const out = [];
    while (y < endY || (y === endY && m <= endM)) {
      out.push({year: y, month: m, label: `${MONTH_NAMES[m - 1]} ${y}`});
      m += 1;
      if (m > 12) {
        m = 1;
        y += 1;
      }
    }
    return out;
  }

  function indexForDay(months, day) {
    if (!day || !months.length) return Math.max(0, months.length - 1);
    const key = day.slice(0, 7);
    const idx = months.findIndex((m) => monthKey(m.year, m.month) === key);
    return idx >= 0 ? idx : Math.max(0, months.length - 1);
  }

  function paintMonthGrid(grid, month, byDate, max, selectedDay, onSelectDay) {
    grid.replaceChildren();
    const first = new Date(Date.UTC(month.year, month.month - 1, 1));
    const mondayFirst = (first.getUTCDay() + 6) % 7;
    for (let i = 0; i < mondayFirst; i++) {
      const empty = document.createElement("span");
      empty.className = "cal-day empty";
      grid.append(empty);
    }
    const dim = new Date(Date.UTC(month.year, month.month, 0)).getUTCDate();
    for (let dayNum = 1; dayNum <= dim; dayNum++) {
      const iso = `${month.year}-${String(month.month).padStart(2, "0")}-${String(dayNum).padStart(2, "0")}`;
      const hit = byDate[iso];
      const cell = document.createElement(hit ? "button" : "span");
      cell.className = "cal-day" + (hit ? " has-hits" : "") + (iso === selectedDay ? " selected" : "");
      cell.textContent = String(dayNum);
      if (hit) {
        cell.type = "button";
        cell.style.setProperty("--hit", (0.25 + 0.75 * (hit.observations / max)).toFixed(3));
        cell.title = `${iso} · ${hit.observations} obs · ${hit.weekday}`;
        cell.addEventListener("click", () => onSelectDay(iso));
      }
      grid.append(cell);
    }
  }

  /**
   * Render a navigable calendar into `box`.
   * Returns a controller: { setSelectedDay(day), getMonthIndex(), destroy() }
   */
  function mountCalendar(box, calendar, opts) {
    const onSelectDay = opts && opts.onSelectDay ? opts.onSelectDay : () => {};
    let selectedDay = (opts && opts.selectedDay) || null;
    const days = (calendar && calendar.days) || [];
    box.replaceChildren();

    if (!days.length) {
      box.textContent = (opts && opts.emptyText) || "No sighting days.";
      return {
        setSelectedDay() {},
        getMonthIndex() { return 0; },
        destroy() { box.replaceChildren(); },
      };
    }

    const months = buildMonths(calendar);
    const byDate = Object.fromEntries(days.map((d) => [d.date, d]));
    const max = Math.max(...days.map((d) => d.observations), 1);
    let monthIndex = indexForDay(months, selectedDay || days[days.length - 1].date);

    const nav = document.createElement("div");
    nav.className = "cal-nav";
    const prev = document.createElement("button");
    prev.type = "button";
    prev.className = "cal-nav-btn";
    prev.setAttribute("aria-label", "Previous month");
    prev.textContent = "←";
    const label = document.createElement("div");
    label.className = "cal-nav-label";
    const next = document.createElement("button");
    next.type = "button";
    next.className = "cal-nav-btn";
    next.setAttribute("aria-label", "Next month");
    next.textContent = "→";
    nav.append(prev, label, next);

    const range = document.createElement("p");
    range.className = "hint tiny cal-nav-range";

    const section = document.createElement("div");
    section.className = "cal-month";
    const dow = document.createElement("div");
    dow.className = "cal-dow";
    for (const name of ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]) {
      const cell = document.createElement("span");
      cell.textContent = name;
      dow.append(cell);
    }
    const grid = document.createElement("div");
    grid.className = "cal-grid";
    section.append(dow, grid);

    box.append(nav, range, section);

    function render() {
      const month = months[monthIndex];
      const oldest = months[0];
      const newest = months[months.length - 1];
      label.textContent = month.label || `${MONTH_NAMES[month.month - 1]} ${month.year}`;
      range.textContent =
        `Showing ${monthIndex + 1} of ${months.length} month(s) with data · ` +
        `oldest ${oldest.label} · newest ${newest.label}`;
      prev.disabled = monthIndex <= 0;
      next.disabled = monthIndex >= months.length - 1;
      paintMonthGrid(grid, month, byDate, max, selectedDay, onSelectDay);
    }

    prev.addEventListener("click", () => {
      if (monthIndex <= 0) return;
      monthIndex -= 1;
      render();
    });
    next.addEventListener("click", () => {
      if (monthIndex >= months.length - 1) return;
      monthIndex += 1;
      render();
    });

    render();

    return {
      setSelectedDay(day) {
        selectedDay = day;
        if (day) monthIndex = indexForDay(months, day);
        render();
      },
      getMonthIndex() {
        return monthIndex;
      },
      destroy() {
        box.replaceChildren();
      },
    };
  }

  global.cytCalendarUi = {mountCalendar, buildMonths};
})(window);

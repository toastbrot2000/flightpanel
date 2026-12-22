// Einstellungsseite (settings.py, GET /settings): speichert als JSON, zeigt Fehler am Feld, schaltet Karten nach
// Themen und eicht das Sichtfeld mit den Flugzeugen aus display.json, als Liste
// und als Kompass. Eine Datei statt eines Skripts in der Seite: Die Content-Security-Policy erlaubt nur Skripte vom
// Server selbst. Was von außen kommt (Callsigns und Typen aus ADS-B, Fehlertexte mit dem Getippten), kommt nur als
// textContent auf die Seite, nie als HTML.
"use strict";

(() => {
  const form = document.getElementById("settings");
  const status = document.getElementById("status");
  const saveButton = form.querySelector(".save");
  let dirty = false;
  let saving = false;

  // ------------------------------------------------------------------------------------------ Speichern --
  function say(text, tone) {
    status.textContent = text;
    status.className = tone ? "status " + tone : "status";
  }

  function changed() {
    dirty = true;
    say("Noch nicht gespeichert.", "dirty");
  }

  // Das Bedienelement einer Zeile, das man sehen und antippen kann (nicht das versteckte Feld dahinter)
  function visibleControl(row) {
    return row.querySelector("input:not([type=hidden]), select, textarea");
  }

  function clearError(row) {
    row.classList.remove("invalid");
    const error = row.querySelector(".error");
    if (error) {
      error.hidden = true;
      error.textContent = "";
    }
    const control = visibleControl(row);
    if (control) control.removeAttribute("aria-invalid");
  }

  function showError(key, message) {
    const row = typeof key === "string" ? document.getElementById("row-" + key) : null;
    const error = row && row.querySelector(".error");
    if (!error) {
      say(message, "bad");
      return;
    }
    for (let box = row.closest("details"); box; box = box.parentElement.closest("details")) box.open = true;
    error.textContent = friendly(message);
    error.hidden = false;
    row.classList.add("invalid");
    const control = visibleControl(row);
    if (control) {
      control.setAttribute("aria-invalid", "true");
      control.focus({ preventScroll: true });
    }
    row.scrollIntoView({ block: "center" });      // sofort: ein sanftes Scrollen bricht die Liste beim Eichen ab
    say("Nicht gespeichert, ein Feld passt nicht.", "bad");
  }

  // Am Feld ohne den Namen und das Getippte davor, die stehen ja daneben: "HOME_LAT='95': erlaubt: -90 bis 90"
  // wird "Erlaubt: -90 bis 90."
  function friendly(message) {
    const text = message.replace(/^[A-Z][A-Z0-9_]*='(?:[^']|'(?!:))*':\s*/, "").trim();
    if (!text) return message;
    return text.charAt(0).toUpperCase() + text.slice(1) + (/[.!?]$/.test(text) ? "" : ".");
  }

  function flash(row) {
    if (!row) return;
    row.classList.remove("took");
    void row.offsetWidth;                       // die Animation neu starten
    row.classList.add("took");
  }

  function setField(key, value) {
    const control = document.getElementById("f-" + key);
    if (!control) return;
    control.value = value;
    const row = document.getElementById("row-" + key);
    if (row) {
      clearError(row);
      flash(row);
    }
    changed();
    drawCompass();
  }

  // Alle Felder: leer heißt Standard (null). Wer data-default trägt (Schalter, Regler, Uhrzeiten, Aufteilung,
  // Infoseiten), zeigt den Standard als Wert; steht er noch da, geht auch null.
  function collect() {
    const settings = {};
    for (const control of form.querySelectorAll("[data-key]")) {
      if (control.disabled) continue;              // stellt nur der Betreiber ein (panels set)
      const key = control.dataset.key;
      const fallback = control.dataset.default;
      let value = control.type === "checkbox" ? (control.checked ? "1" : "0") : control.value.trim();
      if (value === "" || (fallback !== undefined && value === fallback)) value = null;
      settings[key] = value;
    }
    return settings;
  }

  async function save(event) {
    event.preventDefault();
    if (saving) return;
    saving = true;
    for (const row of form.querySelectorAll(".invalid")) clearError(row);
    saveButton.disabled = true;
    saveButton.textContent = "Speichere …";
    say("Speichere …", "busy");
    try {
      const response = await fetch(form.action, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ settings: collect() }),
      });
      let answer = {};
      try {
        answer = await response.json();
      } catch (e) {
        // keine JSON-Antwort, etwa ein Fehler unterwegs: unten der Status
      }
      if (response.ok && answer.ok === true) {
        dirty = false;
        say("Gespeichert. Das Panel zeigt es gleich.", "good");
      } else {
        showError(answer.key, typeof answer.error === "string" ? answer.error
          : "Nicht gespeichert (HTTP " + response.status + ").");
      }
    } catch (e) {
      say("Keine Verbindung zum Server, nichts gespeichert.", "bad");
    } finally {
      saving = false;
      saveButton.disabled = false;
      saveButton.textContent = "Speichern";
    }
  }

  form.addEventListener("submit", save);
  for (const type of ["input", "change"]) {
    form.addEventListener(type, (event) => {
      const control = event.target;
      const row = control.closest && control.closest(".field");
      if (!row) return;
      if (row.classList.contains("invalid")) clearError(row);
      changed();
    });
  }
  window.addEventListener("beforeunload", (event) => {
    if (!dirty) return;
    event.preventDefault();
    event.returnValue = "";
  });

  // ------------------------------------------------------------------- Zusammengesetzte Bedienelemente --
  // Sie schreiben ihren Wert in das versteckte Feld mit data-key, das collect() liest.
  const hiddenFor = (box) => document.getElementById("f-" + box.dataset.for);

  for (const box of form.querySelectorAll(".layouts")) {
    box.addEventListener("change", (event) => {
      if (event.target.type === "radio") hiddenFor(box).value = event.target.value;
    });
  }

  for (const box of form.querySelectorAll(".check-chips")) {
    box.addEventListener("change", () => {
      const picked = [...box.querySelectorAll("input:checked")].map((input) => input.value);
      hiddenFor(box).value = picked.join(",");
    });
  }

  // Uhrzeiten; bei der Ruhezeit mit Schalter, aus ist ein leeres Fenster (00:00-00:00)
  function composeTimes(box) {
    const [from, to] = [...box.querySelectorAll("input[type=time]")].map((input) => input.value);
    hiddenFor(box).value = from && to ? from + "-" + to : "";
  }
  for (const box of form.querySelectorAll(".times")) {
    box.addEventListener("change", () => composeTimes(box));
  }
  for (const toggle of form.querySelectorAll(".times-on")) {
    const box = form.querySelector('.times[data-for="' + toggle.dataset.for + '"]');
    toggle.addEventListener("change", () => {
      box.hidden = !toggle.checked;
      if (toggle.checked) composeTimes(box);
      else hiddenFor(box).value = "00:00-00:00";
    });
  }

  // Regler: Anzeige in Prozent des Maximums
  for (const range of form.querySelectorAll("input[type=range]")) {
    const out = document.getElementById("out-" + range.dataset.key);
    const show = () => {
      const share = Number(range.value) / Number(range.max || 1);
      out.textContent = Math.round(share * 100) + " %";
      range.setAttribute("aria-valuetext", out.textContent);
    };
    range.addEventListener("input", show);
    show();
  }

  // Themen: ein Schalter für mehrere Karten. Gespeichert werden nur die Karten; ist ein Teil an, steht der Schalter
  // auf an und sagt es dazu.
  const themes = [...form.querySelectorAll("[data-cards]")].map((toggle) => ({
    toggle,
    about: document.getElementById(toggle.getAttribute("aria-describedby")),
    text: document.getElementById(toggle.getAttribute("aria-describedby")).textContent,
    cards: toggle.dataset.cards.split(" ").map((key) => document.getElementById("f-" + key)),
  }));
  function showThemes() {
    for (const theme of themes) {
      const on = theme.cards.filter((card) => card.checked).length;
      theme.toggle.checked = on > 0;
      theme.about.textContent = on && on < theme.cards.length
        ? on + " von " + theme.cards.length + " Karten an." : theme.text;
    }
  }
  for (const theme of themes) {
    theme.toggle.addEventListener("change", () => {
      for (const card of theme.cards) card.checked = theme.toggle.checked;
      showThemes();
    });
    for (const card of theme.cards) card.addEventListener("change", showThemes);
  }
  showThemes();

  // -------------------------------------------------------------------------------------------- Eichen --
  const calib = document.getElementById("calib");
  const planes = document.getElementById("planes");
  const planesNote = document.getElementById("planes-note");
  const calibNote = document.getElementById("calib-note");
  const compass = document.getElementById("compass");
  const viewText = document.getElementById("view-text");
  const MAX_PLANES = 8;
  const REFRESH_MS = 5000;
  const HOLD_MS = 4000;                        // nach dem Antippen: die Liste steht still, nichts verrutscht
  const decimal = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 1 });
  const WINDS = ["N", "NNO", "NO", "ONO", "O", "OSO", "SO", "SSO", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];
  const VIEW = { now: ["im Sichtfeld", "view now"], soon: ["gleich im Sichtfeld", "view soon"] };
  const ACTIONS = [                            // Feld, Wert, Knopf, was es ist
    ["VIEW_FROM", "az", "Links", "Linker Rand des Sichtfelds"],
    ["VIEW_TO", "az", "Rechts", "Rechter Rand des Sichtfelds"],
    ["VIEW_MIN_ELEV", "elev", "Höhe", "Mindesthöhe"],
  ];
  let holdUntil = 0;
  let inView = true;
  let lastPlanes = [];

  const finite = (v) => typeof v === "number" && Number.isFinite(v);

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function note(text) {
    if (planesNote.textContent !== text) planesNote.textContent = text;
  }

  // Ein Feld als Zahl: was drinsteht, sonst der Standard aus dem Platzhalter
  function number(key) {
    const control = document.getElementById("f-" + key);
    if (!control) return NaN;
    const text = control.value.trim() || control.placeholder || "";
    return Number(text);
  }

  function plane(p) {
    const az = Math.round(p.az) % 360;
    const elev = Math.round(p.elev * 10) / 10;
    const head = node("div", "plane-head");
    head.append(node("span", "cs", String(p.callsign || p.icao24 || "?")));
    if (p.type) head.append(node("span", "type", String(p.type)));
    const view = VIEW[p.in_view];
    head.append(node("span", view ? view[1] : "view", view ? view[0] : "außerhalb"));
    const data = node("div", "plane-data");     // umbrochen wird nur zwischen den Angaben, nie vor "km"
    const facts = ["Richtung " + az + "° " + WINDS[Math.round(az / 22.5) % 16],
      "Höhenwinkel " + decimal.format(elev) + "°", decimal.format(p.dist_km) + " km"];
    facts.forEach((text, i) => {
      if (i) data.append(" · ");
      data.append(node("span", "fact", text));
    });
    const actions = node("div", "plane-actions");
    for (const [key, what, label, name] of ACTIONS) {
      const button = node("button", "", label);
      button.type = "button";
      button.dataset.set = key;              // kein data-key: das wäre ein Feld des Formulars
      button.dataset.value = String(what === "az" ? az : elev);
      button.dataset.name = name;
      button.setAttribute("aria-label", name + " übernehmen: " + button.dataset.value + "°");
      actions.append(button);
    }
    const item = node("li", "plane");
    item.append(head, data, actions);
    return item;
  }

  function show(nearby) {
    const usable = nearby.filter((p) => p && finite(p.az) && finite(p.elev) && finite(p.dist_km))
      .sort((a, b) => a.dist_km - b.dist_km);
    lastPlanes = usable;
    const shown = usable.slice(0, MAX_PLANES);
    planes.replaceChildren(...shown.map(plane));
    if (!usable.length) note("Gerade kein Flugzeug in der Nähe. Die Liste füllt sich von selbst.");
    else if (usable.length > shown.length) note("Die " + shown.length + " nächsten von " + usable.length
      + " Flugzeugen, alle 5 s neu.");
    else note("Alle 5 s neu.");
    drawCompass();
  }

  async function refresh() {
    if (document.hidden || !inView || Date.now() < holdUntil) return;
    try {
      const response = await fetch("display.json", { cache: "no-store" });
      if (!response.ok) throw new Error("HTTP " + response.status);
      const model = await response.json();
      if (Date.now() < holdUntil) return;    // inzwischen angetippt
      show(Array.isArray(model.nearby) ? model.nearby : []);
    } catch (e) {
      note("Flugzeuge gerade nicht abrufbar, neuer Versuch in 5 s.");
    }
  }

  // Das Sichtfeld in Worten, unter dem Kompass
  function describeView(from, to) {
    const wind = (deg) => WINDS[Math.round((((deg % 360) + 360) % 360) / 22.5) % 16];
    if (!Number.isFinite(from) || !Number.isFinite(to)) return "";
    if (Math.abs(to - from) >= 360) return "Blick rundum";
    return "Blick von " + wind(from) + " bis " + wind(to) + " (" + Math.round(from) + "° bis " + Math.round(to) + "°)";
  }

  // Kompass von oben, Norden oben: das Sichtfeld als Fächer, die Flugzeuge als Punkte nach Richtung und Entfernung
  function drawCompass() {
    if (!compass || !compass.getContext) return;
    const css = getComputedStyle(document.documentElement);
    const color = (name) => css.getPropertyValue(name).trim();
    const ratio = window.devicePixelRatio || 1;
    const size = compass.clientWidth || 280;
    if (compass.width !== Math.round(size * ratio)) {
      compass.width = compass.height = Math.round(size * ratio);
    }
    const ctx = compass.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, size, size);
    const c = size / 2;
    const r = c - 22;
    // Maßstab: das fernste Flugzeug am Rand; ohne Flugzeuge der Umkreis
    const farthest = Math.max(0, ...lastPlanes.map((p) => p.dist_km));
    const range = Math.ceil(Math.max(5, farthest ? farthest * 1.1 : number("RADIUS_KM") || 40));
    const rad = (deg) => ((deg - 90) * Math.PI) / 180;

    // Ringe
    ctx.lineWidth = 1;
    ctx.strokeStyle = color("--line");
    for (const k of [1 / 3, 2 / 3, 1]) {
      ctx.beginPath();
      ctx.arc(c, c, r * k, 0, Math.PI * 2);
      ctx.stroke();
    }

    // Sichtfeld
    let from = number("VIEW_FROM");
    let to = number("VIEW_TO");
    viewText.textContent = describeView(from, to);
    if (Number.isFinite(from) && Number.isFinite(to)) {
      const all = Math.abs(to - from) >= 360 || (from === 0 && to === 360);
      const reach = Math.min(1, (Number.isFinite(number("VIEW_MAX_KM")) ? number("VIEW_MAX_KM") : range) / range);
      ctx.fillStyle = color("--accent-soft");
      ctx.strokeStyle = color("--accent-line");
      ctx.beginPath();
      if (all) {
        ctx.arc(c, c, r * reach, 0, Math.PI * 2);
      } else {
        if (to < from) to += 360;
        ctx.moveTo(c, c);
        ctx.arc(c, c, r * reach, rad(from), rad(to));
        ctx.closePath();
      }
      ctx.fill();
      ctx.stroke();
    }

    // Himmelsrichtungen
    ctx.fillStyle = color("--muted");
    ctx.font = "600 12px " + color("--font");
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    [["N", 0], ["O", 90], ["S", 180], ["W", 270]].forEach(([label, deg]) => {
      ctx.fillText(label, c + Math.cos(rad(deg)) * (r + 12), c + Math.sin(rad(deg)) * (r + 12));
    });

    // Flugzeuge
    for (const p of lastPlanes) {
      const d = Math.min(1, p.dist_km / range) * r;
      const x = c + Math.cos(rad(p.az)) * d;
      const y = c + Math.sin(rad(p.az)) * d;
      ctx.beginPath();
      ctx.arc(x, y, p.in_view === "now" ? 4.5 : 3.5, 0, Math.PI * 2);
      ctx.fillStyle = p.in_view === "now" ? color("--accent") : color("--text");
      ctx.fill();
    }

    // Das Fenster in der Mitte
    ctx.beginPath();
    ctx.arc(c, c, 4, 0, Math.PI * 2);
    ctx.fillStyle = color("--strong");
    ctx.fill();
    ctx.fillStyle = color("--muted");
    ctx.font = "11px " + color("--font");
    ctx.textAlign = "right";
    ctx.textBaseline = "alphabetic";
    ctx.fillText(decimal.format(range) + " km", size - 4, size - 4);
  }

  planes.addEventListener("pointerdown", () => {
    holdUntil = Date.now() + HOLD_MS;
  });
  planes.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-set]");
    if (!button) return;
    holdUntil = Date.now() + HOLD_MS;
    setField(button.dataset.set, button.dataset.value);
    calibNote.textContent = button.dataset.name + ": " + button.dataset.value + "° übernommen. Speichern nicht "
      + "vergessen.";
  });
  for (const key of ["VIEW_FROM", "VIEW_TO", "VIEW_MAX_KM", "RADIUS_KM"]) {
    const control = document.getElementById("f-" + key);
    if (control) control.addEventListener("input", drawCompass);
  }
  window.addEventListener("resize", drawCompass);

  // Nur abrufen, solange das Eichen zu sehen ist: Sonst verschöbe die wachsende Liste, was darunter steht.
  if ("IntersectionObserver" in window) {
    new IntersectionObserver((entries) => {
      inView = entries.some((entry) => entry.isIntersecting);
      if (inView) refresh();
    }).observe(calib);
  }
  document.addEventListener("visibilitychange", refresh);
  drawCompass();
  refresh();
  setInterval(refresh, REFRESH_MS);
})();

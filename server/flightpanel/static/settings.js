// Die Einstellungen auf der Seite unter / (settings.py): Jede Änderung geht sofort an den Server, einzeln, und lässt
// sich zurücknehmen. Bild, Flüge und Flugdaten holt preview.js; von dort kommt jedes Modell als Ereignis "model", und
// "look" sagt ihm, welche Karte es zeigen soll. Eine Datei statt eines Skripts in der Seite: Die
// Content-Security-Policy erlaubt nur Skripte vom Server selbst. Was von außen kommt (Callsigns aus ADS-B, Fehlertexte
// mit dem Getippten), kommt nur als textContent auf die Seite, nie als HTML.
"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const form = $("settings");
  const read = (name) => JSON.parse(form.dataset[name]);
  const state = read("state");                 // NAME -> gespeicherter Wert als Text; was fehlt, steht auf Standard
  const defaults = read("defaults");
  const calmValues = read("calm");             // was "Ruhig" stattdessen vorgibt
  const KEEP = new Set(["VIEW_FROM", "VIEW_TO"]);      // immer ausdrücklich: Ohne sie gälte das Panel als neu
  const decimal = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 1 });
  const WINDS = ["Norden", "Nordosten", "Osten", "Südosten", "Süden", "Südwesten", "Westen", "Nordwesten"];
  const wind = (deg) => WINDS[Math.round((((deg % 360) + 360) % 360) / 45) % 8];
  const finite = (v) => typeof v === "number" && Number.isFinite(v);
  let model = null;                            // das letzte Modell; null: Server nicht erreichbar
  let started = false;                         // schon eine Antwort (oder ein Fehler) da

  // ---------------------------------------------------------------------------------------------- Werte --
  function fallback(key) {
    if (key !== "CALM" && state.CALM === "1" && key in calmValues) return calmValues[key];
    return key in defaults ? defaults[key] : "1";      // Karten stehen nicht in defaults: ohne Angabe an
  }
  const value = (key) => (key in state ? state[key] : fallback(key));
  const amount = (key) => Number(value(key));
  const same = (a, b) => a === b || (a !== "" && b !== "" && Number(a) === Number(b));

  // Wie ein Wert gespeichert wird: Standard ist null
  function stored(key, v) {
    if (v === null || v === "") return null;
    return !KEEP.has(key) && same(String(v), fallback(key)) ? null : String(v);
  }

  function put(changes) {
    for (const [key, v] of Object.entries(changes)) {
      if (v === null) delete state[key];
      else state[key] = v;
    }
  }

  // ------------------------------------------------------------------------------------------ Speichern --
  const toast = $("toast");
  const undoButton = $("undo");
  let toastTimer = 0;
  let undo = null;
  let queue = Promise.resolve();               // eins nach dem anderen, in der Reihenfolge des Antippens

  function say(text, before) {
    $("toast-text").textContent = text;
    undo = before || null;
    undoButton.hidden = !undo;
    toast.classList.toggle("bad", before === undefined);
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      if (toast.contains(document.activeElement)) return;
      toast.hidden = true;
    }, undo ? 7000 : 5000);
  }

  undoButton.addEventListener("click", () => {
    const before = undo;
    toast.hidden = true;
    if (before) commit(before, "Zurückgenommen", true);
  });

  async function send(changes) {
    let response;
    try {
      response = await fetch(form.action, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ settings: changes }),
      });
    } catch (e) {
      return { error: "Keine Verbindung zum Server, nichts gespeichert." };
    }
    let answer = {};
    try {
      answer = await response.json();
    } catch (e) {
      // keine JSON-Antwort, etwa ein Fehler unterwegs: unten der Status
    }
    if (response.ok && answer.ok === true) return {};
    return { key: answer.key, error: typeof answer.error === "string" ? answer.error
      : "Nicht gespeichert (HTTP " + response.status + ")." };
  }

  // Die Seite zeigt die Änderung sofort und nimmt sie zurück, wenn der Server sie ablehnt.
  function commit(wanted, text, isUndo) {
    const changes = {};
    const before = {};
    for (const [key, v] of Object.entries(wanted)) {
      const next = isUndo ? v : stored(key, v);
      const now = key in state ? state[key] : null;
      if (next === now) continue;
      changes[key] = next;
      before[key] = now;
    }
    if (!Object.keys(changes).length) {
      draw();
      return;
    }
    put(changes);
    draw();
    queue = queue.then(() => send(changes)).then((answer) => {
      if (!answer.error) {
        say(text, isUndo ? null : before);
        return;
      }
      for (const [key, v] of Object.entries(changes)) {      // inzwischen erneut geändert: das Neuere gilt
        if ((key in state ? state[key] : null) === v) put({ [key]: before[key] });
      }
      const row = typeof answer.key === "string" && answer.key in changes ? $("row-" + answer.key) : null;
      if (row && row.querySelector(".error")) showError(row, friendly(answer.error));
      else say(friendly(answer.error));
      draw();
    });
  }

  // Ohne den Namen und das Getippte davor: "HOME_ALT_M='x': erlaubt: 0 bis 5000" wird "Erlaubt: 0 bis 5000."
  function friendly(message) {
    const text = message.replace(/^[A-Z][A-Z0-9_]*='(?:[^']|'(?!:))*':\s*/, "").trim();
    if (!text) return message;
    return text.charAt(0).toUpperCase() + text.slice(1) + (/[.!?]$/.test(text) ? "" : ".");
  }

  const control = (row) => row.querySelector("input:not([type=hidden])");

  function showError(row, text) {
    const error = row.querySelector(".error");
    error.textContent = text;
    error.hidden = false;
    row.classList.add("invalid");
    control(row).setAttribute("aria-invalid", "true");
    say("Nicht gespeichert, ein Wert passt nicht.");
  }

  function clearError(row) {
    if (!row || !row.classList.contains("invalid")) return;
    row.classList.remove("invalid");
    row.querySelector(".error").hidden = true;
    control(row).removeAttribute("aria-invalid");
  }

  form.addEventListener("submit", (event) => event.preventDefault());

  // ------------------------------------------------------------------------------------ Das Panel oben --
  const items = [...form.querySelectorAll("[data-cards]")].map((toggle) => {
    const id = toggle.id.slice(3);
    return { id, toggle, keys: toggle.dataset.cards.split(" "), about: toggle.dataset.about,
      name: $("name-" + id).textContent, note: $("note-" + id), look: form.querySelector('[data-look="' + id + '"]') };
  });
  const LOOK_MS = 6000;                        // Einträge mit mehreren Karten zeigen sie in der Vorschau reihum
  let looking = null;
  let lookTimer = 0;

  const cardOn = (key) => state[key] !== "0";
  const itemOn = (item) => item.keys.some(cardOn);

  function look(item) {
    clearInterval(lookTimer);
    looking = item;
    let turn = 0;
    const show = () => {
      const card = item ? item.keys[turn % item.keys.length].slice(5).toLowerCase() : null;
      document.dispatchEvent(new CustomEvent("look", { detail: card }));
      turn += 1;
    };
    show();
    if (item && item.keys.length > 1) lookTimer = setInterval(show, LOOK_MS);
    drawItems();
    drawCaption();
  }

  function flip(item, on) {
    if (on) look(item);
    else if (looking === item) look(null);
    commit(Object.fromEntries(item.keys.map((key) => [key, on ? null : "0"])),
      item.name + (on ? " eingeschaltet" : " ausgeschaltet"));
  }

  for (const item of items) {
    item.toggle.addEventListener("change", () => flip(item, item.toggle.checked));
    item.look.addEventListener("click", () => look(looking === item ? null : item));
  }

  const groups = [...form.querySelectorAll("[data-group]")].map((button) => ({
    button,
    name: $("g-" + button.dataset.group).textContent,
    items: items.filter((item) => $("rows-" + button.dataset.group).contains(item.toggle)),
  }));
  for (const group of groups) {
    group.button.addEventListener("click", () => {
      const off = group.items.some(itemOn);
      if (off && group.items.includes(looking)) look(null);
      commit(Object.fromEntries(group.items.flatMap((item) => item.keys).map((key) => [key, off ? "0" : null])),
        group.name + (off ? " ausgeschaltet" : " eingeschaltet"));
    });
  }

  function flightTitle(id) {
    const f = (Array.isArray(model.flights) ? model.flights : []).find((x) => x && x.icao24 === id);
    if (!f) return "Ein Flug";
    const who = f.airline || f.label || f.callsign || "Ein Flug";
    if (f.status === "ARR" && f.origin) return who + " aus " + f.origin;
    if (f.status === "DEP" && f.dest) return who + " nach " + f.dest;
    return who;
  }

  // Was oben steht: [Name, Satz, Eintrag mit Schalter]
  function caption() {
    if (looking) return [looking.name + " · Vorschau, nur hier", looking.about, looking];
    if (!started) return ["Lade …", "", null];
    if (!model) return ["Server nicht erreichbar", "Das Bild ist das letzte, das ankam.", null];
    const showing = model.showing;
    if (!showing) return ["Läuft gerade", "", null];          // nach einer Änderung, bis zum nächsten Bild
    if (showing.setup) return ["Noch nicht eingerichtet", "Das Panel wartet auf Standort und Blickrichtung.", null];
    if (model.away) return ["Das Panel ist aus oder offline", "Flüge kommen wieder, sobald es sich meldet.", null];
    if (model.quiet) return ["Das Panel ist dunkel", "Nachts aus bis " + value("QUIET_HOURS").split("-")[1] + " Uhr.", null];
    const stale = model.stale ? "Gerade keine frischen Flugdaten." : "";
    if (showing.card) {
      const item = items.find((x) => x.keys.includes("CARD_" + showing.card.toUpperCase()));
      return item ? [item.name + " · läuft gerade", stale || item.about, item] : ["Läuft gerade", stale, null];
    }
    if (showing.flight) {
      return [flightTitle(showing.flight) + " · läuft gerade", stale || "Flüge kommen immer zuerst.", null];
    }
    return ["Das Panel ist dunkel", stale || "Es gibt gerade nichts zu zeigen.", null];
  }

  let captioned = null;
  function drawCaption() {
    const [name, about, item] = caption();
    if ($("cap-name").textContent !== name) $("cap-name").textContent = name;
    if ($("cap-about").textContent !== about) $("cap-about").textContent = about;
    $("cap-back").hidden = !looking;
    $("cap-label").hidden = !item;
    captioned = item;
    if (item) {
      $("cap-on").checked = itemOn(item);
      $("cap-on").setAttribute("aria-label", item.name + " auf dem Panel zeigen");
    }
  }
  $("cap-on").addEventListener("change", (event) => {
    if (captioned) flip(captioned, event.target.checked);
  });
  $("cap-back").addEventListener("click", () => look(null));

  function drawItems() {
    for (const item of items) {
      const on = item.keys.filter(cardOn).length;
      item.toggle.checked = on > 0;
      item.look.setAttribute("aria-pressed", String(looking === item));
      item.note.textContent = looking === item ? "Vorschau läuft oben"
        : on && on < item.keys.length ? on + " von " + item.keys.length + " Bildern an" : "";
    }
    for (const group of groups) group.button.textContent = group.items.some(itemOn) ? "Alle aus" : "Alle an";
  }

  // ------------------------------------------------------------------------------ Fenster und Flugzeuge --
  const SVG = "http://www.w3.org/2000/svg";
  const RIM = 140;                             // Radius des Kompasses in seinen Einheiten
  const compass = $("compass");
  const reach = $("f-RADIUS_KM");
  const HIGH = 20000;                          // "Auch hohe Überflüge": höher fliegt keine Airline
  let view = null;                             // {from, to} beim Ziehen, noch nicht gespeichert
  let picked = null;                           // icao24 des angetippten Flugzeugs
  let lastView = [120, 240];                   // wohin es von "Rundum" zurückgeht

  function svg(tag, attributes, text) {
    const element = document.createElementNS(SVG, tag);
    for (const [name, v] of Object.entries(attributes)) element.setAttribute(name, String(v));
    if (text !== undefined) element.textContent = text;
    return element;
  }

  const edges = () => view || { from: amount("VIEW_FROM"), to: amount("VIEW_TO") };
  function span() {                            // wie Config.view_span
    const { from, to } = edges();
    return to - from >= 360 ? 360 : (((to - from) % 360) + 360) % 360 || 360;
  }
  const around = () => (model && Array.isArray(model.around) ? model.around : [])
    .filter((p) => p && finite(p.az) && finite(p.elev) && finite(p.dist_km));
  const only = () => value("VIEW_ONLY") === "1";
  const far = () => (reachHeld !== null ? reachHeld
    : only() ? Math.min(amount("RADIUS_KM"), amount("VIEW_MAX_KM")) : amount("RADIUS_KM"));
  let reachHeld = null;                        // der Regler, solange man ihn zieht

  // Warum ein Flugzeug nicht aufs Panel kommt; "" heißt: Es passt.
  function reason(p) {
    if (p.other && value("SHOW_OTHER") !== "1") return "Fehlt: Privatflieger und Hubschrauber sind aus.";
    if (finite(p.alt_m) && p.alt_m > amount("MAX_ALT_M")) {
      return "Fehlt: Fliegt höher als " + decimal.format(amount("MAX_ALT_M")) + " m."
        + (amount("MAX_ALT_M") <= Number(defaults.MAX_ALT_M) ? " Hohe Überflüge sind aus." : "");
    }
    if (p.dist_km > far()) return "Fehlt: Weiter weg als " + decimal.format(far()) + " km.";
    if (only()) {
      if ((((p.az - edges().from) % 360) + 360) % 360 > span()) return "Fehlt: Außerhalb deines Fensters.";
      if (p.elev < amount("VIEW_MIN_ELEV")) return "Fehlt: Steht zu tief, hinter dem, was im Weg ist.";
      if (p.elev > amount("VIEW_MAX_ELEV")) return "Fehlt: Steht zu hoch über dem Fenster.";
    }
    return "";
  }

  function drawCompass() {
    const planes = around();
    const top = Math.max(80, far());
    const px = (km) => RIM * Math.sqrt(Math.min(km, top) / top);     // nahe Flugzeuge brauchen mehr Platz
    const at = (deg, r) => {
      const rad = ((deg - 90) * Math.PI) / 180;
      return [(Math.cos(rad) * r).toFixed(1), (Math.sin(rad) * r).toFixed(1)];
    };
    const { from, to } = edges();
    const wide = span();
    const r = px(far());
    const focus = compass.contains(document.activeElement) ? document.activeElement.dataset.id : null;
    const parts = [20, 50, top].map((km) => svg("circle", { class: "ring", r: px(km).toFixed(1) }));
    parts.push(svg("circle", { class: "reach", r: r.toFixed(1) }));
    if (wide >= 360) {
      parts.push(svg("circle", { class: "sector", r: r.toFixed(1) }));
    } else {
      parts.push(svg("path", { class: "sector", d: "M0 0L" + at(from, r).join(" ") + "A" + r.toFixed(1) + " "
        + r.toFixed(1) + " 0 " + (wide > 180 ? 1 : 0) + " 1 " + at(to, r).join(" ") + "Z" }));
    }
    for (const [label, deg] of [["N", 0], ["O", 90], ["S", 180], ["W", 270]]) {
      const [x, y] = at(deg, 158);
      parts.push(svg("text", { x, y, "aria-hidden": "true" }, label));
    }
    for (const p of planes) {
      const missing = reason(p);
      const dot = svg("g", { class: "dot" + (missing ? "" : " on") + (picked === p.icao24 ? " sel" : ""),
        transform: "translate(" + at(p.az, px(p.dist_km)).join(" ") + ")", tabindex: 0, role: "button",
        "aria-pressed": picked === p.icao24, "data-id": "p-" + p.icao24,
        "aria-label": p.callsign + ", " + wind(p.az) + ", " + decimal.format(p.dist_km) + " km"
          + (missing ? "" : ", passt") });
      dot.append(svg("circle", { class: "hit", r: 15 }), svg("circle", { class: "pt", r: missing ? 4.5 : 6 }));
      parts.push(dot);
    }
    if (wide < 360) {
      for (const [side, deg, label] of [["from", from, "Linker Rand"], ["to", to, "Rechter Rand"]]) {
        const handle = svg("g", { class: "handle", transform: "translate(" + at(deg, RIM).join(" ") + ")", tabindex: 0,
          role: "slider", "aria-label": label, "aria-valuemin": 0, "aria-valuemax": 360, "aria-valuenow": deg,
          "aria-valuetext": wind(deg) + ", " + decimal.format(deg) + "°", "data-id": "h-" + side });
        handle.append(svg("circle", { class: "hit", r: 24 }), svg("circle", { class: "knob", r: 9 }));
        parts.push(handle);
      }
    }
    parts.push(svg("circle", { class: "home", r: 4 }));
    compass.replaceChildren(...parts);
    if (focus) {
      const again = [...compass.querySelectorAll("[data-id]")].find((x) => x.dataset.id === focus);
      if (again) again.focus({ preventScroll: true });
    }

    const fits = planes.filter((p) => !reason(p)).length;
    $("count").textContent = !planes.length ? "Gerade ist kein Flugzeug in der Nähe."
      : fits + " von " + planes.length + (planes.length === 1 ? " Flugzeug passt" : " Flugzeugen passen");
    $("view-text").textContent = wide >= 360 ? "Blick rundum" : "Blick von " + wind(from) + " bis " + wind(to);
    $("drag-hint").hidden = wide >= 360;
    $("round").textContent = wide >= 360 ? "Nicht rundum" : "Rundum";
    drawWhy(planes);
  }

  function drawWhy(planes) {
    const p = planes.find((x) => x.icao24 === picked);
    $("why-edges").hidden = !p;
    if (!p) {
      $("why-plane").textContent = "";
      $("why-text").textContent = planes.length
        ? "Tippe ein Flugzeug an, dann steht hier, ob es aufs Panel kommt und warum nicht." : "";
      $("why").hidden = !planes.length;
      return;
    }
    $("why").hidden = false;
    $("why-plane").textContent = p.callsign + ", " + wind(p.az) + ", " + decimal.format(p.dist_km) + " km weg"
      + (finite(p.alt_m) ? ", " + decimal.format(p.alt_m) + " m hoch" : "");
    const missing = reason(p);
    const shown = (model.flights || []).some((f) => f && f.icao24 === p.icao24);
    $("why-text").textContent = missing || (shown ? "Ist gerade auf dem Panel dabei."
      : "Passt. Das Panel zeigt höchstens " + value("MAX_FLIGHTS") + " Flüge im Wechsel, andere kommen gerade zuerst.");
  }

  function pointed(event) {                    // die Richtung unter dem Finger, in 5-Grad-Schritten
    const box = compass.getBoundingClientRect();
    const deg = (Math.atan2(event.clientX - box.left - box.width / 2,
      -(event.clientY - box.top - box.height / 2)) * 180) / Math.PI;
    return (Math.round(deg / 5) * 5 + 360) % 360;
  }

  const target = (event, prefix) => {
    const element = event.target.closest("[data-id]");
    return element && element.dataset.id.startsWith(prefix) ? element.dataset.id.slice(prefix.length) : null;
  };

  function saveView(from, to, text) {
    commit({ VIEW_FROM: from, VIEW_TO: to }, text);
  }

  let drag = null;
  compass.addEventListener("pointerdown", (event) => {
    const side = target(event, "h-");
    if (!side) return;
    drag = side;
    view = edges();
    compass.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  compass.addEventListener("pointermove", (event) => {
    if (!drag) return;
    const deg = pointed(event);
    const other = view[drag === "from" ? "to" : "from"];
    if (deg === view[drag] || deg === other % 360) return;
    view = { ...view, [drag]: deg };
    drawCompass();
  });
  compass.addEventListener("pointerup", () => {
    if (!drag) return;
    const { from, to } = view;
    drag = null;
    view = null;
    saveView(from, to, "Blickrichtung gespeichert");
  });
  compass.addEventListener("pointercancel", () => {
    drag = null;
    view = null;
    drawCompass();
  });
  function pick(id) {
    picked = picked === id ? null : id;
    drawCompass();
  }
  compass.addEventListener("click", (event) => {
    const id = target(event, "p-");
    if (id) pick(id);
  });
  compass.addEventListener("keydown", (event) => {
    const id = target(event, "p-");
    if (id && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      pick(id);
    }
    const side = target(event, "h-");
    const step = { ArrowRight: 5, ArrowUp: 5, ArrowLeft: -5, ArrowDown: -5 }[event.key];
    if (!side || !step) return;
    event.preventDefault();
    const next = { ...edges() };
    next[side] = (next[side] + step + 360) % 360;
    if (next.from !== next.to % 360) saveView(next.from, next.to, "Blickrichtung gespeichert");
  });
  $("why-edges").addEventListener("click", (event) => {
    const button = event.target.closest("[data-edge]");
    const p = around().find((x) => x.icao24 === picked);
    if (!button || !p) return;
    const left = button.dataset.edge === "VIEW_FROM";
    let { from, to } = edges();
    if (span() >= 360) [from, to] = left ? [p.az, (p.az + 120) % 360] : [(p.az + 240) % 360, p.az];   // erster Rand
    else if (left) from = p.az;
    else to = p.az;
    if (from !== to % 360) saveView(from, to, (left ? "Linker" : "Rechter") + " Rand gespeichert");
  });
  $("round").addEventListener("click", () => {
    if (span() >= 360) {
      saveView(lastView[0], lastView[1], "Blickrichtung gespeichert");
    } else {
      lastView = [edges().from, edges().to];
      saveView(0, 360, "Blick rundum gespeichert");
    }
  });

  for (const radio of $("which").querySelectorAll("input")) {
    radio.addEventListener("change", () => commit({ VIEW_ONLY: radio.value }, "Auswahl gespeichert"));
  }
  for (const radio of $("in-the-way").querySelectorAll("input")) {
    radio.addEventListener("change", () => commit({ VIEW_MIN_ELEV: radio.value }, "Was im Weg steht, ist gespeichert"));
  }
  $("high").addEventListener("change", (event) => {
    commit({ MAX_ALT_M: event.target.checked ? HIGH : null },
      "Hohe Überflüge " + (event.target.checked ? "eingeschaltet" : "ausgeschaltet"));
  });
  reach.addEventListener("input", () => {
    reachHeld = Number(reach.value);
    drawReach();
    drawCompass();
  });
  // Eine Entfernung: Eine früher eigens gesetzte Sichtweite fällt mit der ersten Änderung weg.
  reach.addEventListener("change", () => {
    const km = reach.value;
    reachHeld = null;
    commit({ RADIUS_KM: km, VIEW_MAX_KM: null }, "Bis " + km + " km gespeichert");
  });

  function drawReach() {
    const text = "bis " + decimal.format(far()) + " km";
    $("out-RADIUS_KM").textContent = text;
    reach.setAttribute("aria-valuetext", text);
    $("hint-RADIUS_KM").textContent = "Tageszahlen, seltene Flugzeuge und Notfälle zählen von selbst bis "
      + decimal.format(Math.max(Number(reach.dataset.scan), far())) + " km.";
  }

  function drawWindow() {
    $("f-VIEW_ONLY").value = value("VIEW_ONLY");
    for (const radio of $("which").querySelectorAll("input")) radio.checked = radio.value === value("VIEW_ONLY");
    $("which-text").textContent = only() ? "Nur Flugzeuge, die du gerade aus dem Fenster sehen kannst."
      : "Auch Flugzeuge, die hinter dem Haus vorbeifliegen. Was du sehen kannst, kommt zuerst.";
    let known = false;
    for (const radio of $("in-the-way").querySelectorAll("input")) {
      radio.checked = Number(radio.value) === amount("VIEW_MIN_ELEV");
      known = known || radio.checked;
    }
    $("way-text").textContent = known ? "" : "Genau eingestellt: ab " + decimal.format(amount("VIEW_MIN_ELEV"))
      + "° über dem Horizont.";
    $("high").checked = amount("MAX_ALT_M") > Number(defaults.MAX_ALT_M);
    if (reachHeld === null) reach.value = String(far());
    drawReach();
    drawCompass();
  }

  // --------------------------------------------------------------------------- Alle Felder mit data-key --
  const fields = [...form.querySelectorAll("[data-key]")]
    .filter((x) => x !== reach && x.dataset.key !== "VIEW_ONLY").map((input) => {
      const row = $("row-" + input.dataset.key);
      const box = row.querySelector(".times, .layouts, .check-chips");
      return { key: input.dataset.key, input, row, box, label: $("label-" + input.dataset.key)
        || row.querySelector(".label"), kind: box ? box.className.split(" ")[0] : input.type };
    });
  const OFF_HOURS = "00:00-00:00";             // Uhrzeiten mit Schalter: aus ist ein leeres Fenster
  let held = null;                             // Regler, den man gerade zieht

  const PAINT = {
    checkbox: (f, v) => {
      f.input.checked = v === "1";
    },
    range: (f, v) => {
      if (held !== f) f.input.value = v;
      drawLevel(f);
    },
    text: (f) => {
      if (!f.row.classList.contains("invalid") && document.activeElement !== f.input) f.input.value = state[f.key] || "";
      if (f.key !== "HOME_ALT_M") f.input.placeholder = fallback(f.key).replace(/\.0$/, "");
    },
    times: (f, v) => {
      const toggle = f.row.querySelector(".times-on");
      const off = Boolean(toggle) && v.split("-")[0] === v.split("-")[1];
      const shown = (off ? fallback(f.key) : v).split("-");
      if (toggle) toggle.checked = !off;
      f.box.hidden = off;
      f.box.querySelectorAll("input").forEach((input, i) => {
        if (document.activeElement !== input) input.value = shown[i] || "";
      });
    },
    layouts: (f, v) => {
      for (const radio of f.box.querySelectorAll("input")) radio.checked = radio.value === v;
    },
    "check-chips": (f, v) => {
      for (const box of f.box.querySelectorAll("input")) box.checked = v.split(",").includes(box.value);
    },
  };

  function drawLevel(f) {
    const text = Math.round((Number(f.input.value) / Number(f.input.max)) * 100) + " %";
    $("out-" + f.key).textContent = text;
    f.input.setAttribute("aria-valuetext", text);
  }

  function savedText(f) {
    return f.label.textContent + " gespeichert";
  }

  for (const f of fields) {
    f.row.addEventListener("input", () => clearError(f.row));
    if (f.kind === "checkbox") {
      f.input.addEventListener("change", () => commit({ [f.key]: f.input.checked ? "1" : "0" },
        f.label.textContent + (f.input.checked ? ": an" : ": aus")));
    } else if (f.kind === "range") {
      f.input.addEventListener("input", () => {
        held = f;
        drawLevel(f);
      });
      f.input.addEventListener("change", () => {
        held = null;
        commit({ [f.key]: f.input.value }, "Helligkeit gespeichert");
      });
    } else if (f.kind === "text") {
      f.input.addEventListener("change", () => commit({ [f.key]: f.input.value.trim().replace(",", ".") },
        savedText(f)));
      f.input.addEventListener("blur", () => PAINT.text(f));
    } else if (f.kind === "times") {
      const toggle = f.row.querySelector(".times-on");
      const inputs = [...f.box.querySelectorAll("input")];
      f.box.addEventListener("change", () => {
        const [from, to] = inputs.map((input) => input.value);
        if (from && to) commit({ [f.key]: from + "-" + to }, savedText(f));
        else if (!from && !to) commit({ [f.key]: null }, savedText(f));
      });
      f.box.addEventListener("focusout", (event) => {        // nur eine Zeit da: zurück zum Gespeicherten
        if (!f.box.contains(event.relatedTarget)) setTimeout(() => PAINT.times(f, value(f.key)));
      });
      if (toggle) {
        toggle.addEventListener("change", () => commit({ [f.key]: toggle.checked ? null : OFF_HOURS },
          f.label.textContent + (toggle.checked ? ": an" : ": aus")));
      }
    } else if (f.kind === "layouts") {
      f.box.addEventListener("change", (event) => {
        look(null);
        commit({ [f.key]: event.target.value }, "Aufteilung gespeichert");
      });
    } else {
      f.box.addEventListener("change", () => {
        const chosen = [...f.box.querySelectorAll("input:checked")].map((input) => input.value);
        if (chosen.length) {
          commit({ [f.key]: chosen.join(",") }, savedText(f));
        } else {
          draw();
          say("Eine Infoseite muss bleiben.");
        }
      });
    }
  }

  // Alles unter "Erweitert" außer dem Sichtfeld, das oben noch einmal steht
  const resets = fields.filter((f) => f.row.closest("#sec-adv .group + .group")).map((f) => f.key);
  $("reset").addEventListener("click", () => {
    for (const f of fields) clearError(f.row);
    commit(Object.fromEntries(resets.map((key) => [key, null])), "Anzeige und Licht stehen auf Standard");
  });

  // --------------------------------------------------------------------------------------- Alles zeigen --
  function drawSummaries() {
    const on = items.filter(itemOn).length;
    $("sum-idle").textContent = on === items.length ? "Alles an"
      : on ? on + " von " + items.length + " an" : "Alles aus, das Panel bleibt dann dunkel";
    const { from, to } = edges();
    $("sum-window").textContent = (!only() ? "Alles ringsum" : span() >= 360 ? "Rundum" : wind(from) + " bis "
      + wind(to)) + ", bis " + decimal.format(far()) + " km";
    const layout = fields.find((f) => f.key === "LAYOUT").box.querySelector("input:checked");
    $("sum-look").textContent = (layout ? layout.parentElement.textContent.trim() : "")
      + (value("CALM") === "1" ? ", ruhig" : "");
    const share = (key) => $("out-" + key).textContent;
    const [start, end] = value("QUIET_HOURS").split("-");
    $("sum-light").textContent = share("BRIGHTNESS_DAY") + " am Tag, " + share("BRIGHTNESS_EVENING") + " am Abend"
      + (start !== end ? ", aus von " + start + " bis " + end : "");
    const evening = $("hint-BRIGHTNESS_EVENING");
    evening.textContent = value("DAY_HOURS") ? "Ab " + value("DAY_HOURS").split("-")[1] + " Uhr."
      : "Ab Sonnenuntergang.";
    const own = [...resets, "HOME_ALT_M", "VIEW_MAX_ELEV"].filter((key) => key in state).length;
    $("sum-adv").textContent = !own ? "Alles auf Standard" : own === 1 ? "1 eigener Wert" : own + " eigene Werte";
  }

  function draw() {
    for (const f of fields) PAINT[f.kind](f, value(f.key));
    drawItems();
    drawCaption();
    drawWindow();
    drawSummaries();
  }

  document.addEventListener("model", (event) => {
    const first = !started;
    started = true;
    model = event.detail;
    drawCaption();
    if (!drag && $("sec-window").open) drawCompass();
    // Die Liste der Flüge schiebt die Einstellungen nach unten: beim Aufruf mit Sprungziel noch einmal hin
    if (first && location.hash === "#einstellungen") $("einstellungen").scrollIntoView();
  });
  $("sec-window").addEventListener("toggle", drawCompass);

  if (matchMedia("(min-width: 48rem)").matches) {
    for (const id of ["sec-idle", "sec-window"]) $(id).open = true;
  }
  draw();
})();

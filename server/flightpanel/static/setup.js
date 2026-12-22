// Einrichtung (settings.py render_setup): Standort, Blickrichtung, Themen, ein Schritt je Bildschirm. Gespeichert wird
// am Ende alles zusammen, und nur, was hier gewählt wurde: Vorhandenes bleibt. Texte vom Server nur als textContent.
"use strict";

(() => {
  const form = document.getElementById("setup");
  const steps = [...form.querySelectorAll(".step")];
  const progress = document.getElementById("progress");
  const error = document.getElementById("setup-error");
  const next = document.getElementById("next");
  const back = document.getElementById("back");
  const skip = document.getElementById("skip");
  const LAST = 3;                 // danach kommt nur noch "Fertig"
  const HALF = 60;                // so weit sieht man aus einem Fenster etwa zu jeder Seite, Grad
  const chosen = {};              // NAME -> Wert, was gespeichert wird
  let step = 1;
  let saving = false;

  function fail(text) {
    error.textContent = text;
    error.hidden = !text;
  }

  function show(n) {
    step = n;
    fail("");
    steps.forEach((section) => {
      section.hidden = Number(section.dataset.step) !== n;
    });
    const done = n > LAST;
    progress.textContent = done ? "" : "Schritt " + n + " von " + LAST;
    document.getElementById("setup-bar").hidden = done;
    back.hidden = n === 1;
    skip.hidden = n !== 1;
    next.textContent = n === LAST ? "Fertig" : "Weiter";
    window.scrollTo(0, 0);
    steps[n - 1].querySelector("h1").focus({ preventScroll: true });
  }

  // ------------------------------------------------------------------------------------------- Standort --
  const paste = document.getElementById("paste");
  const pasteNote = document.getElementById("paste-note");
  const pasteHint = pasteNote.textContent;
  const locate = document.getElementById("locate");

  function pasteSay(text, tone) {
    pasteNote.textContent = text;
    pasteNote.className = tone ? "hint " + tone : "hint";
  }

  function takePlace(place, text) {
    chosen.HOME_LAT = place.lat;
    chosen.HOME_LON = place.lon;
    fail("");
    pasteSay(text, "good");
  }

  paste.addEventListener("input", () => {
    delete chosen.HOME_LAT;
    delete chosen.HOME_LON;
    const place = parseCoordinates(paste.value);
    if (place) takePlace(place, "Standort übernommen.");
    else if (paste.value.trim()) pasteSay("Zwei Zahlen mit Punkt, etwa 52.52, 13.40.", "bad");
    else pasteSay(pasteHint);
  });

  if (canLocate()) {
    locate.hidden = false;
    locate.addEventListener("click", async () => {
      locate.disabled = true;
      pasteSay("Frage den Standort ab …");
      try {
        const place = await locatePhone();
        paste.value = "";
        takePlace(place, "Standort übernommen, auf etwa " + place.accuracy + " m genau.");
      } catch (e) {
        pasteSay("Der Browser gibt den Standort nicht frei. Füge stattdessen die Koordinaten ein.", "bad");
      }
      locate.disabled = false;
    });
  }

  // -------------------------------------------------------------------------------------- Blickrichtung --
  const heading = document.getElementById("heading");
  const headingNote = document.getElementById("heading-note");
  const turn = (deg) => String(Math.round(((deg % 360) + 360) % 360));

  function lookTo(deg) {
    chosen.VIEW_FROM = turn(deg - HALF);
    chosen.VIEW_TO = turn(deg + HALF);
    fail("");
  }

  form.querySelector(".dial").addEventListener("change", (event) => {
    headingNote.textContent = "";
    if (event.target.value === "all") {
      chosen.VIEW_FROM = "0";
      chosen.VIEW_TO = "360";
      fail("");
    } else {
      lookTo(Number(event.target.value));
    }
  });

  // Der Kompass des Handys: iOS fragt vorher und nennt die Richtung selbst, Android zählt gegen den Uhrzeigersinn
  if (window.isSecureContext && "DeviceOrientationEvent" in window && navigator.maxTouchPoints > 0) {
    const type = "ondeviceorientationabsolute" in window ? "deviceorientationabsolute" : "deviceorientation";
    const unavailable = "Der Kompass ist nicht verfügbar. Tippe die Richtung oben an.";
    heading.hidden = false;
    heading.addEventListener("click", async () => {
      heading.disabled = true;
      headingNote.textContent = "Halte das Handy flach, die Oberkante zeigt aus dem Fenster …";
      try {
        if (typeof DeviceOrientationEvent.requestPermission === "function"
            && await DeviceOrientationEvent.requestPermission() !== "granted") throw new Error("abgelehnt");
      } catch (e) {
        headingNote.textContent = unavailable;
        heading.disabled = false;
        return;
      }
      let last = null;
      const listen = (event) => {
        if (typeof event.webkitCompassHeading === "number") last = event.webkitCompassHeading;
        else if (event.absolute && typeof event.alpha === "number") last = 360 - event.alpha;
      };
      window.addEventListener(type, listen);
      setTimeout(() => {                      // Zeit, das Handy auszurichten; es gilt der letzte Wert
        window.removeEventListener(type, listen);
        heading.disabled = false;
        if (last === null) {
          headingNote.textContent = unavailable;
          return;
        }
        const near = turn(Math.round(last / 45) * 45);
        form.querySelector('.dial input[value="' + near + '"]').checked = true;
        lookTo(last);
        headingNote.textContent = "Gemessen: " + turn(last) + "°. Stimmt es nicht, tippe die Richtung oben an.";
      }, 4000);
    });
  }

  // --------------------------------------------------------------------------------------------- Themen --
  for (const toggle of form.querySelectorAll("[data-cards]")) {
    toggle.addEventListener("change", () => {
      for (const key of toggle.dataset.cards.split(" ")) chosen[key] = toggle.checked ? null : "0";
    });
  }

  // ------------------------------------------------------------------------------------------ Speichern --
  async function save() {
    saving = true;
    next.disabled = true;
    next.textContent = "Speichere …";
    let problem = "";
    let at = LAST;
    try {
      const response = await fetch(form.action, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ settings: chosen }),
      });
      const answer = await response.json().catch(() => ({}));
      if (!response.ok || answer.ok !== true) {
        problem = typeof answer.error === "string" ? answer.error : "Nicht gespeichert (HTTP " + response.status + ").";
        if (/^HOME_/.test(answer.key || "")) at = 1;
        else if (/^VIEW_/.test(answer.key || "")) at = 2;
      }
    } catch (e) {
      problem = "Keine Verbindung zum Server, nichts gespeichert.";
    }
    saving = false;
    next.disabled = false;
    if (problem) {
      show(at);
      fail(problem);
      return;
    }
    document.getElementById("result").src = "/frame.png?t=" + Date.now();
    show(LAST + 1);
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (saving) return;
    if (step === 1 && !chosen.HOME_LAT && (form.dataset.place !== "1" || paste.value.trim())) {
      fail("Gib zuerst an, wo das Panel steht.");
    } else if (step === 2 && !chosen.VIEW_FROM && form.dataset.view !== "1") {
      fail("Wähle eine Richtung, oder Rundum.");
    } else if (step === LAST) {
      save();
    } else {
      show(step + 1);
    }
  });
  back.addEventListener("click", () => show(step - 1));
})();

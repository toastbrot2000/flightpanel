// Standort für die Einrichtung (setup.js): eingefügte Koordinaten oder der Standort des Telefons. Nichts davon geht
// woandershin als an diesen Server.
"use strict";

// "52.52, 13.40" oder "52.52 13.40", wie Karten-Apps sie kopieren: Breite und Länge mit Punkt; sonst null
function parseCoordinates(text) {
  const match = /^\s*\(?(-?\d{1,3}(?:\.\d+)?)°?\s*(?:,\s*|\s+)(-?\d{1,3}(?:\.\d+)?)°?\)?\s*$/.exec(text);
  if (!match || Math.abs(Number(match[1])) > 90 || Math.abs(Number(match[2])) > 180) return null;
  return { lat: match[1], lon: match[2] };
}

// Den Standort des Telefons gibt es nur über HTTPS (der Zugang von außen), im Heimnetz über HTTP nicht
function canLocate() {
  return window.isSecureContext && "geolocation" in navigator;
}

function locatePhone() {
  return new Promise((resolve, reject) => {
    navigator.geolocation.getCurrentPosition((position) => resolve({
      lat: position.coords.latitude.toFixed(5),
      lon: position.coords.longitude.toFixed(5),
      accuracy: Math.round(position.coords.accuracy),
    }), reject, { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 });
  });
}

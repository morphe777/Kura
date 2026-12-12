// Kura admin — seul script maison (CSP script-src 'self', aucun script inline).
document.addEventListener("click", function (ev) {
  var btn = ev.target.closest("[data-copy]");
  if (!btn) return;
  var el = document.getElementById(btn.getAttribute("data-copy"));
  if (!el || !navigator.clipboard) return;
  navigator.clipboard.writeText(el.textContent.trim()).then(function () {
    var old = btn.textContent;
    btn.textContent = "Copié";
    setTimeout(function () { btn.textContent = old; }, 1500);
  });
});
// Fenêtres : fermées par Échap, par la croix, ou par un clic en dehors (sur le fond).
function closeModal() { var m = document.getElementById("modal"); if (m) m.innerHTML = ""; }
document.addEventListener("keydown", function (ev) { if (ev.key === "Escape") closeModal(); });
document.addEventListener("click", function (ev) {
  if (ev.target.closest("[data-close-modal]") || ev.target.classList.contains("modal-backdrop")) closeModal();
});
// Bulles d'aide « i » (E58) : ouvertes par CSS (survol / focus) ; ici, on les garde dans l'écran
// en les ouvrant vers la gauche quand elles déborderaient à droite.
function placeTip(btn) {
  var tip = btn.nextElementSibling;
  if (!tip || !tip.classList.contains("tip")) return;
  tip.classList.remove("left", "right");
  requestAnimationFrame(function () {
    var r = tip.getBoundingClientRect();
    if (r.right > document.documentElement.clientWidth - 8) tip.classList.add("left");
    else if (r.left < 8) tip.classList.add("right");
  });
}
document.addEventListener("mouseover", function (ev) {
  var b = ev.target.closest && ev.target.closest("button.info"); if (b) placeTip(b);
});
document.addEventListener("focusin", function (ev) {
  var b = ev.target.closest && ev.target.closest("button.info"); if (b) placeTip(b);
});
// Bascule de thème : auto → clair → sombre. Choix mémorisé dans un cookie non sensible
// (lu côté serveur pour poser data-theme dès le rendu, donc sans flash).
var THEMES = { auto: ["◐", "automatique"], light: ["☀", "clair"], dark: ["☾", "sombre"] };
var NEXT = { auto: "light", light: "dark", dark: "auto" };
document.addEventListener("click", function (ev) {
  var btn = ev.target.closest("[data-theme-toggle]");
  if (!btn) return;
  var next = NEXT[btn.getAttribute("data-theme-current")] || "auto";
  var root = document.documentElement;
  if (next === "auto") root.removeAttribute("data-theme"); else root.setAttribute("data-theme", next);
  document.cookie = "kura_theme=" + next + "; Path=/admin; Max-Age=31536000; SameSite=Strict; Secure";
  btn.setAttribute("data-theme-current", next);
  btn.textContent = THEMES[next][0];
  btn.title = "Thème : " + THEMES[next][1] + " (cliquer pour changer)";
  btn.setAttribute("aria-label", "Thème : " + THEMES[next][1]);
});
// Catégorie (E60) : nom technique proposé depuis le libellé (accents retirés, une majuscule par
// mot, tirets), tant que l'utilisateur ne l'a pas saisi lui-même.
function techName(text) {
  var words = text.normalize("NFKD").replace(/[̀-ͯ]/g, "").split(/[^A-Za-z0-9]+/).filter(Boolean);
  return words.map(function (w) { return w.charAt(0).toUpperCase() + w.slice(1).toLowerCase(); })
    .join("-").slice(0, 32).replace(/-+$/, "");
}
document.addEventListener("input", function (ev) {
  var t = ev.target;
  if (t.hasAttribute && t.hasAttribute("data-tech-source")) {
    var dst = document.getElementById(t.getAttribute("data-tech-source"));
    if (dst && !dst.dataset.touched) dst.value = techName(t.value);
  } else if (t.id === "m-name") {
    t.dataset.touched = t.value ? "1" : "";
  }
});
// Rôles (E61) : Écriture, Déplacement, Suppression cochent la Lecture de la même catégorie.
document.addEventListener("change", function (ev) {
  var t = ev.target;
  if (!t.checked || !t.hasAttribute || !t.hasAttribute("data-implies")) return;
  var form = t.form;
  var v = t.getAttribute("data-implies");
  form.querySelectorAll('input[name="g"]').forEach(function (i) { if (i.value === v) i.checked = true; });
});
// Menu « ⋯ » : un seul ouvert ; refermé après un choix ou un clic ailleurs.
document.addEventListener("click", function (ev) {
  document.querySelectorAll("details.menu[open]").forEach(function (d) {
    if (!d.contains(ev.target) || ev.target.closest(".menu-list button")) d.removeAttribute("open");
  });
});
// Réglages : le bouton Enregistrer signale les modifications non enregistrées.
document.addEventListener("input", markDirty);
document.addEventListener("change", markDirty);
function markDirty(ev) {
  var form = ev.target.form;
  if (!form || !form.hasAttribute("data-dirty-watch")) return;
  var bar = form.querySelector(".savebar");
  if (!bar || bar.classList.contains("dirty")) return;
  bar.classList.add("dirty");
  var msg = bar.querySelector("[data-dirty-msg]");
  if (msg) msg.textContent = "Modifications non enregistrées.";
}

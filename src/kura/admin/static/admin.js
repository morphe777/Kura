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
document.addEventListener("keydown", function (ev) {
  if (ev.key === "Escape") { var m = document.getElementById("modal"); if (m) m.innerHTML = ""; }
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

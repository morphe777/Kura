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

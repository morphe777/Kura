// Kura : thème choisi (cookie non sensible kura_theme = light | dark ; absent = automatique),
// appliqué avant le premier rendu pour éviter un flash. Seul script hors du bundle.
(() => {
  const m = document.cookie.match(/(?:^|; )kura_theme=(light|dark)(?:;|$)/);
  if (m) document.documentElement.setAttribute('data-theme', m[1]);
})();

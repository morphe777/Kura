// Parcours clés de l'administration (E77), dans un vrai navigateur, contre `kura serve` (vault de fixture).
// Les tests s'enchaînent sur un même serveur (workers: 1) : chacun repart d'une connexion.
import { createHmac } from 'node:crypto';
import { expect, type Page, test } from '@playwright/test';

const PASSWORD = 'e2e horse battery staple'; // tests/e2e_server.py
let totpSecret = '';

function base32(s: string): Buffer {
  const alpha = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  let bits = '';
  for (const ch of s.replace(/=+$/, '')) bits += alpha.indexOf(ch).toString(2).padStart(5, '0');
  const out: number[] = [];
  for (let i = 0; i + 8 <= bits.length; i += 8) out.push(Number.parseInt(bits.slice(i, i + 8), 2));
  return Buffer.from(out);
}

/** Code TOTP (RFC 6238, SHA-1, 30 s, 6 chiffres) ; `step` décale d'un pas (anti-rejeu côté serveur). */
function totp(secret: string, step = 0): string {
  const counter = Math.floor(Date.now() / 1000 / 30) + step;
  const buf = Buffer.alloc(8);
  buf.writeBigUInt64BE(BigInt(counter));
  const h = createHmac('sha1', base32(secret)).update(buf).digest();
  const o = h[h.length - 1] & 0xf;
  const n = ((h[o] & 0x7f) << 24) | (h[o + 1] << 16) | (h[o + 2] << 8) | h[o + 3];
  return String(n % 1_000_000).padStart(6, '0');
}

async function login(page: Page, password = PASSWORD) {
  await page.goto('/admin/');
  await page.getByLabel('Mot de passe').fill(password);
  await page.getByRole('button', { name: 'Se connecter' }).click();
}

async function loggedIn(page: Page) {
  await login(page);
  if (totpSecret) {
    await page.getByLabel(/Code à 6 chiffres/).fill(totp(totpSecret, 1)); // validé seul à 6 chiffres
  }
  await expect(page.getByRole('navigation', { name: 'Navigation principale' })).toBeVisible();
}

test('connexion : mauvais mot de passe refusé, puis tableau de bord', async ({ page }) => {
  const errors: string[] = [];
  page.on('console', (m) => m.type() === 'error' && errors.push(m.text()));
  await login(page, 'mauvais mot de passe');
  await expect(page.getByRole('alert')).toContainText('Identifiants invalides.');
  await login(page);
  await expect(page.getByRole('heading', { level: 1 })).toContainText('Tableau de bord');
  await expect(page.getByRole('link', { name: 'Tableau de bord' })).toHaveAttribute('aria-current', 'page');
  // Aucune violation de CSP ni erreur de script.
  expect(errors.filter((e) => /Content Security Policy|Refused/.test(e))).toEqual([]);
});

test('tableau de bord (E101) : pastille, tuiles, période, Tout acquitter', async ({ page }) => {
  await loggedIn(page);
  // Pastille rouge des notes non classées (le vault de fixture en contient).
  await expect(page.getByRole('link', { name: /Non classées/ }).locator('.nav-count')).toBeVisible();
  const tiles = page.getByRole('region', { name: /Indicateurs sur 24 h/ });
  await expect(tiles.locator('.tile')).toHaveCount(6);
  await page.getByRole('navigation', { name: 'Période' }).getByRole('link', { name: '7 jours' }).click();
  await expect(page.locator('.dash-sub')).toContainText('7 derniers jours');
  // Alerte de fixture (fichier iCloud) : acquittement groupé, confirmé.
  const alerts = page.getByRole('region', { name: 'Alertes à acquitter' });
  await expect(alerts).toBeVisible();
  await alerts.getByRole('button', { name: 'Tout acquitter' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Tout acquitter' }).click();
  await expect(alerts).toHaveCount(0);
  await expect(page.getByText('Aucune alerte', { exact: true })).toBeVisible();
});

test('thème : auto → clair → sombre, gardé au rechargement', async ({ page }) => {
  await loggedIn(page);
  const toggle = page.locator('.theme-toggle');
  await expect(toggle).toHaveAttribute('data-theme-current', 'auto');
  await toggle.click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await toggle.click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await expect(page.locator('.theme-toggle')).toHaveAttribute('data-theme-current', 'dark');
});

test('rôles : création avec la matrice (Écriture coche Lecture)', async ({ page }) => {
  await loggedIn(page);
  await page.getByRole('link', { name: 'Rôles' }).click();
  await page.getByRole('button', { name: 'Nouveau rôle' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Nom', { exact: false }).first().fill('Rôle e2e');
  const write = dialog.getByRole('checkbox', { name: /^Écriture — / }).first();
  await write.check();
  const label = (await write.getAttribute('aria-label')) ?? '';
  const cat = label.split(' — ')[1];
  await expect(dialog.getByRole('checkbox', { name: `Lecture — ${cat}` })).toBeChecked();
  await dialog.getByRole('button', { name: 'Enregistrer' }).click();
  await expect(page.getByText('Rôle enregistré.')).toBeVisible();
  await expect(page.getByRole('cell', { name: 'Rôle e2e', exact: true })).toBeVisible();
});

test('jetons : création, secret affiché une fois, suspension, réactivation, révocation', async ({ page }) => {
  await loggedIn(page);
  await page.getByRole('link', { name: 'Jetons' }).click();
  await page.getByRole('link', { name: 'Nouveau jeton' }).first().click();
  await page.locator('#k-name').fill('e2e@agent');
  await page.locator('#k-agent').fill('e2e');
  await page.getByRole('checkbox', { name: /Rôle e2e/ }).check();
  await page.getByRole('button', { name: 'Créer le jeton' }).click();
  await expect(page.getByText('Ce jeton ne sera plus jamais affiché.')).toBeVisible();
  const secret = (await page.locator('#tok').textContent()) ?? '';
  expect(secret).toMatch(/^kura_[A-Za-z0-9_-]{43}$/);
  await page.getByRole('link', { name: 'Terminé, retour aux jetons' }).click();
  // Le secret n'est plus jamais affiché.
  await page.goto('/admin/tokens/secret');
  await expect(page.getByRole('heading', { name: 'Secret déjà affiché' })).toBeVisible();
  await page.getByRole('link', { name: 'Retour aux jetons' }).click();
  const row = page.getByRole('row', { name: /e2e@agent/ });
  await expect(row).toContainText('active');
  const act = async (name: string) => {
    await row.locator('summary[aria-label^="Autres actions"]').click();
    await row.getByRole('menuitem', { name }).click();
    await page.getByRole('dialog').getByRole('button', { name }).click();
  };
  await act('Suspendre');
  await expect(page.getByText('Jeton suspendu.')).toBeVisible();
  await expect(row).toContainText('suspended');
  await act('Réactiver');
  await expect(row).toContainText('active');
  await act('Révoquer');
  await expect(page.getByText('Jeton révoqué.')).toBeVisible();
  await expect(row).toContainText('revoked');
  // Aperçu de visibilité accessible même révoqué.
  await row.getByRole('link', { name: 'Aperçu' }).click();
  await expect(page.getByRole('heading', { name: /Visibilité de « e2e@agent »/ })).toBeVisible();
});

test('catégories : nom technique proposé depuis le libellé', async ({ page }) => {
  await loggedIn(page);
  await page.getByRole('link', { name: 'Catégories' }).click();
  await page.getByRole('button', { name: 'Nouvelle catégorie' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.locator('#m-label').fill('Sécurité Été');
  await expect(dialog.locator('#m-name')).toHaveValue('Securite-Ete');
  await dialog.getByRole('button', { name: 'Enregistrer' }).click();
  await expect(page.getByText('Catégorie enregistrée.')).toBeVisible();
  await expect(page.getByRole('cell', { name: 'Sécurité Été', exact: true })).toBeVisible();
});

test('catégories : case « Jamais exposée aux IA », sans ligne dans les droits des rôles (E94)', async ({
  page,
}) => {
  await loggedIn(page);
  await page.getByRole('link', { name: 'Catégories' }).click();
  await page.getByRole('button', { name: 'Nouvelle catégorie' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.locator('#m-label').fill('Coffre e2e');
  await dialog.getByRole('checkbox', { name: 'Jamais exposée aux IA' }).check();
  await dialog.getByRole('button', { name: 'Enregistrer' }).click();
  await expect(page.getByText('Catégorie enregistrée.')).toBeVisible();
  const row = page.getByRole('row', { name: /Coffre e2e/ });
  await expect(row).toContainText('jamais exposée aux IA');
  // Rouvrir : la case est cochée.
  await row.getByRole('button', { name: 'Modifier Coffre e2e' }).click();
  await expect(dialog.getByRole('checkbox', { name: 'Jamais exposée aux IA' })).toBeChecked();
  await dialog.getByRole('button', { name: 'Annuler' }).click();
  // Rôles : la catégorie n'a pas de ligne dans la matrice.
  await page.getByRole('link', { name: 'Rôles' }).click();
  await page.getByRole('button', { name: 'Nouveau rôle' }).click();
  await expect(dialog.getByRole('checkbox', { name: /^Lecture — / }).first()).toBeVisible();
  await expect(dialog.getByRole('checkbox', { name: 'Lecture — Coffre e2e' })).toHaveCount(0);
});

test('arborescence : dossiers repliés au départ, dépliés au clic, état gardé au rechargement', async ({
  page,
}) => {
  await loggedIn(page);
  const nav = page.getByRole('navigation', { name: 'Navigation principale' });
  await nav.getByRole('link', { name: 'Arborescence' }).click();
  const rows = page.locator('table.tree tbody tr');
  await expect(rows.first()).toBeVisible();
  const top = await rows.count();
  // Au départ, seuls les dossiers du premier niveau.
  await expect(page.locator('table.tree td.folder:not(.d0)')).toHaveCount(0);
  const toggle = page.getByRole('button', { name: /^Déplier / }).first();
  const name = ((await toggle.getAttribute('aria-label')) ?? '').replace('Déplier ', '');
  await toggle.click();
  await expect(page.getByRole('button', { name: `Replier ${name}` })).toHaveAttribute(
    'aria-expanded',
    'true',
  );
  const opened = await rows.count();
  expect(opened).toBeGreaterThan(top);
  await page.reload();
  await expect(rows).toHaveCount(opened);
  await page.getByRole('button', { name: 'Tout replier' }).click();
  await expect(rows).toHaveCount(top);
  await page.getByRole('button', { name: 'Tout déplier' }).click();
  await expect(page.getByRole('button', { name: /^Déplier / })).toHaveCount(0);
  expect(await rows.count()).toBeGreaterThanOrEqual(opened);
});

test('réglages : nom du vault et dossier des projets enregistrés depuis l’administration (E91)', async ({
  page,
}) => {
  await page.goto('/admin/');
  await loggedIn(page);
  await page.getByRole('link', { name: 'Administration' }).click();
  await page.locator('#f-obs').fill('Coffre');
  await page.locator('#f-proj').fill('2. Areas');
  await page.getByRole('button', { name: 'Enregistrer' }).first().click();
  await expect(page.getByText('Enregistré.', { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.locator('#f-obs')).toHaveValue('Coffre');
  await expect(page.locator('#f-proj')).toHaveValue('2. Areas');
});

test('réglages : surveillance des lectures coupée par défaut, seuil enregistré (E98)', async ({ page }) => {
  await page.goto('/admin/');
  await loggedIn(page);
  await page.getByRole('link', { name: 'Administration' }).click();
  await page.getByRole('link', { name: 'Surveillance' }).click();
  await expect(page.locator('#f-wnd')).toHaveValue('0');
  await page.locator('#f-wfh').fill('6');
  await page.getByRole('button', { name: 'Enregistrer' }).first().click();
  await expect(page.getByText('Enregistré.', { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.locator('#f-wfh')).toHaveValue('6');
  await expect(page.locator('#f-wch')).toHaveValue('0');
});

test('réglages : barre Enregistrer, tout ou rien, source à ajouter', async ({ page }) => {
  await loggedIn(page);
  await page.getByRole('link', { name: 'Administration' }).click();
  await expect(page.getByText('Aucune modification.')).toBeVisible();
  await expect(page.getByText(/Contrôles IP applicatifs/)).toBeVisible();
  await page.locator('#f-inbox-max').fill('33');
  await expect(page.getByText('Modifications non enregistrées.')).toBeVisible();
  await page.getByRole('button', { name: 'Enregistrer' }).click();
  await expect(page.getByText('Enregistré.', { exact: true })).toBeVisible();
  await expect(page.locator('#f-inbox-max')).toHaveValue('33');
  // Tout ou rien : une valeur invalide n'enregistre rien.
  await page.locator('#f-inbox-max').fill('44');
  await page.locator('#f-rpm').fill('-5');
  await page.getByRole('button', { name: 'Enregistrer' }).click();
  await expect(page.getByRole('alert')).toBeVisible();
  await page.reload();
  await expect(page.locator('#f-inbox-max')).toHaveValue('33');
  // Source ajoutée depuis l'admin : servie au redémarrage.
  await page.locator('#s-folder').selectOption('docs-tech');
  await page.locator('#s-name').fill('docs');
  await page.getByRole('button', { name: 'Enregistrer' }).click();
  await expect(page.getByText(/redémarrer le conteneur/)).toBeVisible();
  await expect(page.getByRole('row', { name: /docs:/ })).toContainText('au redémarrage');
});

test('arborescence : barre Enregistrer visible, rappel, confirmation avant de quitter (E93)', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1180, height: 480 });
  await loggedIn(page);
  const nav = page.getByRole('navigation', { name: 'Navigation principale' });
  await nav.getByRole('link', { name: 'Arborescence' }).click();
  const select = page.locator('table.tree select').first();
  const save = page.getByRole('button', { name: 'Enregistrer' });
  // Haut de la page : le bas du tableau est hors de l'écran, la barre reste visible.
  await expect(save).toBeInViewport({ ratio: 1 });
  await expect(page.getByText('Aucune modification.')).toBeVisible();
  const before = await select.inputValue();
  const other = before === 'Health' ? 'Finance' : 'Health';
  await select.selectOption(other);
  await expect(page.getByText('Modifications non enregistrées.')).toBeVisible();
  // Revenir à la valeur d'origine : plus rien à enregistrer.
  await select.selectOption(before);
  await expect(page.getByText('Aucune modification.')).toBeVisible();
  // Quitter avec un choix en attente : Annuler garde la page et le choix.
  await select.selectOption(other);
  const dialog = page.getByRole('dialog');
  await nav.getByRole('link', { name: 'Audit' }).click();
  await dialog.getByRole('button', { name: 'Annuler' }).click();
  await expect(page).toHaveURL(/\/admin\/folders$/);
  await expect(select).toHaveValue(other);
  // Une ancre de la même page ne demande rien.
  await page.getByRole('link', { name: 'Incohérences' }).click();
  await expect(dialog).toHaveCount(0);
  // Quitter sans enregistrer : le choix est abandonné.
  await nav.getByRole('link', { name: 'Audit' }).click();
  await dialog.getByRole('button', { name: 'Quitter sans enregistrer' }).click();
  await expect(page).toHaveURL(/\/admin\/audit/);
  await nav.getByRole('link', { name: 'Arborescence' }).click();
  await expect(select).toHaveValue(before);
  // Enregistrer, puis quitter sans question ; la valeur est gardée.
  await select.selectOption(other);
  await save.click();
  await expect(page.getByText('Catégories des dossiers enregistrées.')).toBeVisible();
  await expect(page.getByText('Aucune modification.')).toBeVisible();
  await nav.getByRole('link', { name: 'Audit' }).click();
  await expect(page).toHaveURL(/\/admin\/audit/);
  await nav.getByRole('link', { name: 'Arborescence' }).click();
  await expect(select).toHaveValue(other);
  // Recharger l'onglet avec un choix en attente : avertissement du navigateur.
  await select.selectOption(before);
  const warned = page.waitForEvent('dialog');
  const reload = page.reload().catch(() => null);
  const native = await warned;
  expect(native.type()).toBe('beforeunload');
  await native.accept();
  await reload;
  await expect(select).toHaveValue(other);
});

test("audit : actions de l'admin listées, détail et filtre", async ({ page }) => {
  await loggedIn(page);
  await page.getByRole('link', { name: 'Audit' }).click();
  await expect(page.getByRole('cell', { name: 'token_create' })).toBeVisible();
  await page.getByLabel('Outil / action').fill('token_revoke');
  await page.getByRole('button', { name: 'Filtrer' }).click();
  await expect(page).toHaveURL(/tool=token_revoke/);
  await expect(page.getByRole('cell', { name: 'token_create' })).toHaveCount(0);
  await page.locator('a.row-link').first().click();
  await expect(page.getByRole('heading', { name: /Événement #\d+/ })).toBeVisible();
  await expect(page.getByText('token_revoke').first()).toBeVisible();
});

test('administration : un seul onglet actif (Réglages / Compte)', async ({ page }) => {
  await loggedIn(page);
  await page.getByRole('link', { name: 'Administration' }).click();
  const tabs = page.getByRole('navigation', { name: "Pages de l'administration" });
  await expect(tabs.getByRole('link', { name: 'Réglages' })).toHaveAttribute('aria-current', 'page');
  await expect(tabs.getByRole('link', { name: 'Compte' })).not.toHaveAttribute('aria-current');
  await tabs.getByRole('link', { name: 'Compte' }).click();
  await expect(tabs.getByRole('link', { name: 'Compte' })).toHaveAttribute('aria-current', 'page');
  await expect(tabs.getByRole('link', { name: 'Réglages' })).not.toHaveAttribute('aria-current');
});

test('pied de page : version, commit, scan ; Nouveautés ; fréquence ; rechargement ; rien avant connexion', async ({
  page,
}) => {
  await page.goto('/admin/');
  await expect(page.locator('footer')).toHaveText('Kura');
  await loggedIn(page);
  const foot = page.locator('footer');
  await expect(foot).toContainText(/Kura \d+\.\d+\.\d+ · [0-9a-f]{7}|Kura \d+\.\d+\.\d+ · dev/);
  await expect(foot).toContainText(/index [✓✗] .*\(toutes les 60 s\)/);
  // Version cliquable : 5 dernières versions, puis historique complet.
  const version = await foot.locator('.foot-version').innerText();
  await foot.locator('.foot-version').click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByRole('heading', { level: 2 })).toHaveText('Nouveautés');
  await expect(dialog.getByRole('heading', { level: 3 })).toHaveCount(5);
  await expect(dialog.getByRole('heading', { level: 3 }).first()).toContainText(version);
  await expect(dialog.locator('strong code', { hasText: 'list_changes' })).toBeVisible(); // code dans du gras
  await dialog.getByRole('button', { name: 'Historique complet' }).click();
  await expect(dialog.getByRole('heading', { level: 3, name: /0\.3\.0/ })).toBeVisible();
  await page.keyboard.press('Escape');
  // Fréquence du scan réglable, reprise par le pied de page.
  await page.getByRole('link', { name: 'Administration' }).click();
  await page.getByLabel("Scan de l'index (secondes)").fill('30');
  await page.getByRole('button', { name: 'Enregistrer' }).click();
  await expect(page.getByText('Enregistré.')).toBeVisible();
  await page.getByRole('link', { name: 'Tableau de bord' }).click();
  await expect(foot).toContainText('(toutes les 30 s)');
  // Le serveur annonce une autre version : pastille, qui recharge la page.
  await page.route('**/admin/api/v1/status', async (route) => {
    const r = await route.fetch();
    await route.fulfill({ response: r, json: { ...(await r.json()), version: '9.9.9' } });
  });
  await page.getByRole('link', { name: 'Jetons' }).click();
  await expect(
    page.getByRole('button', { name: /Kura 9\.9\.9 disponible : recharger la page/ }),
  ).toBeVisible();
});

test('page inconnue : 404 dans l’interface', async ({ page }) => {
  await loggedIn(page);
  await page.goto('/admin/nexistepas');
  await expect(page.getByRole('heading', { name: 'Introuvable' })).toBeVisible();
  await page.getByRole('link', { name: 'Retour au tableau de bord' }).click();
  await expect(page.getByRole('heading', { level: 1 })).toContainText('Tableau de bord');
});

test('compte : activation du TOTP, puis connexion en deux étapes', async ({ page }) => {
  await loggedIn(page);
  await page.goto('/admin/settings/account');
  await page.getByRole('button', { name: 'Activer le TOTP' }).click();
  await expect(page.locator('.qr svg')).toBeVisible();
  const secret = ((await page.locator('#totp-secret').textContent()) ?? '').trim();
  await page.getByLabel('Code', { exact: true }).fill(totp(secret));
  await page.getByRole('button', { name: 'Activer', exact: true }).click();
  await expect(page.getByText('TOTP activé.')).toBeVisible();
  totpSecret = secret;
  await page.getByRole('button', { name: 'Déconnexion' }).click();
  await login(page);
  await expect(page.getByRole('heading', { name: 'Vérification en deux étapes' })).toBeVisible();
  // 6 chiffres saisis : validation automatique, sans cliquer sur Valider.
  await page.getByLabel(/Code à 6 chiffres/).fill('000000');
  await expect(page.getByRole('alert')).toContainText('Code invalide.');
  // Code collé tel que Strongbox l'affiche (« 123-456 ») : accepté, validé seul.
  const code = totp(secret, 1);
  await page.getByLabel(/Code à 6 chiffres/).fill(`${code.slice(0, 3)}-${code.slice(3)}`);
  await expect(page.getByRole('heading', { level: 1 })).toContainText('Tableau de bord');
});

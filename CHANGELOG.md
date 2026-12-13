# Changelog

Format [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/), versions [SemVer](https://semver.org/lang/fr/).
Détail des choix : `docs/ECARTS.md`.

## [0.8.1] - 2026-12-13

### Ajouté
- **Pied de page de l'administration** (E78) : version, commit du build et état du scan de l'index
  (✓ ou ✗, nombre de notes, heure du dernier scan, fréquence). Un ✗ renvoie au tableau de bord.
- **Nouveautés** : un clic sur la version ouvre le CHANGELOG de cette version, puis l'historique complet.
- **Pastille « recharger la page »** quand une nouvelle version est déployée alors que l'onglet est ouvert.
- **Fréquence du scan de l'index** réglable dans *Administration › Réglages › Vault* (5 à 3600 s), appliquée
  sans redémarrage.

### Modifié
- Avant connexion, le pied de page n'affiche plus que « Kura » (ni version, ni commit).

### Corrigé
- *Administration* : sur l'onglet *Compte*, *Réglages* restait aussi sélectionné.

## [0.8.0] - 2026-12-12

### Modifié
- **Administration réécrite en front séparé** (E77) : une application React (dossier `web/`) qui ne parle qu'à une
  **API JSON** `/admin/api/v1`, décrite en OpenAPI (`/admin/api/v1/openapi.json`). Même apparence, mêmes pages,
  mêmes actions, mêmes refus. Même image, mêmes ports, même stack : rien à changer au déploiement.
- Sécurité de l'admin inchangée (sessions, TOTP, verrouillage, contrôles IP, audit, CSP `script-src 'self'`) ;
  les écritures exigent en plus du JSON et l'en-tête `X-CSRF-Token`.
- Dépendances `jinja2` et `python-multipart` retirées. L'image se construit en deux temps (front avec Node, puis
  Python) ; l'image finale ne contient pas Node.

### Ajouté
- Test de non-régression du **contrat MCP** (outils, champs, réponses, droits par rôle) : Classy et les autres
  agents voient exactement la même chose qu'en 0.7.
- Parcours e2e Playwright de l'administration (`make e2e`).

### Corrigé
- Formulaire d'un jeton : l'expiration était pré-remplie en UTC ; elle s'affiche désormais à l'heure locale.

## [0.7.0] - 2026-12-12

### Ajouté
- **Ajouter une source depuis l'admin** (E75) : *Administration › Réglages › Sources › Ajouter une source*. Un sous-dossier du dossier parent monté sur `/mnt/sources`, un nom, une catégorie par défaut. Lecture seule ; servie après redémarrage du conteneur ; retrait avec confirmation.
- **Contrôles IP applicables depuis l'admin** (E76) : case *Appliquer les contrôles IP*, liste *Proxys de confiance* (l'IP client est alors lue dans `X-Forwarded-For`), affichage de l'IP retenue pour la connexion en cours. Refus d'un réglage qui vous couperait de l'admin. Secours : `kura admin network-off`.
- Compose : variable **`KURA_SOURCES_DIR`** (dossier parent des sources, monté en lecture seule sur `/mnt/sources`).

### Modifié
- **Page Administration refondue** (E74) : onglets *Réglages* et *Compte*. Réglages = un seul formulaire avec sommaire, **un seul bouton Enregistrer** collé en bas de l'écran, rappel des modifications non enregistrées, enregistrement tout ou rien (Telegram compris). Compte = mot de passe, TOTP, sessions.
- Les bulles d'aide « i » ne reçoivent plus le focus de la touche TAB.

### Corrigé
- Script T-FS : le refus d'un dossier de plus de 50 notes pouvait échouer par intermittence (code 141, `find | head` avec `pipefail`).

## [0.6.3] - 2026-12-12

### Ajouté
- **Rôles standard** créés à la mise à jour (E72) : **Classifier** (seul rôle du jeton du classifier), **Lecteur**, **Rédacteur**, **Rangement**, sur les catégories de niveau 1 et 2. Modifiables et supprimables ; un rôle du même nom déjà présent n'est pas touché.
- **Supprimer un jeton révoqué** (E73) : bouton *Supprimer* dans *Jetons*, avec confirmation. L'audit garde son historique et son nom ; le nom redevient libre.

### Modifié
- Bulles d'aide des rôles et des jetons : droit Métadonnées (`M`) et rôles standard mentionnés.
- Administration : le compteur « note(s) à compléter » passe sous la case « Ajout automatique du front matter ».
- Arborescence : la carte « Dossiers sans catégorie » a le même en-tête que sa voisine ; les valeurs des indicateurs restent alignées quand un libellé tient sur deux lignes.
- Audit : sélecteur « Lignes par page » centré ; détail d'un événement sans `request_id` : simple tiret.
- `deploy/README.md` : redirection `/` → `/admin/` dans le reverse proxy (NPM).

### Corrigé
- Une adresse inconnue sous `/admin/` affichait `{"detail":"Not Found"}` : elle affiche maintenant la page d'erreur de l'interface (après connexion).

## [0.6.2] - 2026-12-12

### Modifié
- **Test T-FS en une commande** (E71) : `bash <(docker run --rm --entrypoint cat morphe777/kura:0.6.2 /app/tfs.sh)` dans le Terminal du Mac mini. Le script crée le dossier de test iCloud, lance lui-même le conteneur de test, demande une seule édition dans Obsidian, affiche OK / ÉCHEC et nettoie. Plus de stack Portainer, de variables ni de copie du vault ; aucun `git` requis sur le Mac.
- Le script T-FS est embarqué dans l'image (`/app/tfs.sh`).

### Retiré
- Stack de test `kura-tfs` (`tests/tfs/compose.yaml`) et script `tfs-host.sh` (fusionné dans `tfs.sh`, option `--host-only`).
- Mesure du rescan dans le T-FS : la prod journalise la durée de chaque scan.

## [0.6.1] - 2026-12-05

### Corrigé
- `list_notes_index` renvoyait `hash: null` pour les notes indexées avant 0.6 et inchangées depuis : le scan incrémental ne les relisait pas, et les colonnes de l'index lues dans le front matter (catégorie, id) gardaient les anciennes clés. Le scan relit désormais toute note sans empreinte ; migration 0006 : relecture complète au démarrage.

## [0.6.0] - 2026-12-05

Classifier local et front matter `kura_*` (E70). Détail et règles : `docs/ECARTS.md` E70.

### Ajouté
- **Outils du classifier** : `list_notes_index` (toutes les notes, paginé : empreinte, catégorie, source du classement, auteur, date, `to_classify`, `replaced_by`) et `set_classification` (catégorie, confiance, source `classifier` ou `human`, contrôle de l'empreinte attendue).
- **Empreinte de contenu** par note : SHA-256 du front matter sans les clés `kura_*` et du corps, gardée dans l'index. Poser le classement ne la change pas.
- **Droit « Métadonnées »** dans les rôles : modifier le front matter (hors `kura_*`), séparé d'« Écriture » (corps de la note).
- **Front matter libre** : un agent peut poser toute clé (ex. `due`, `priority`) par `update_frontmatter` ou `create_note(frontmatter=…)`, hors clés protégées.
- **Ajout automatique du front matter** (Administration, désactivé par défaut) : `kura_id` posé sur les notes écrites dans Obsidian, anciennes clés reprises en `kura_*`, compteur des notes à compléter.
- `kura_author: ai` sur les notes créées par un agent.
- `docs/BACKLOG.md` : suites du classifier non implémentées.

### Modifié
- Clés gérées par Kura sous le préfixe `kura_` : `kura_id`, `kura_category` (remplace `sensitivity`), `kura_agent_edit`, `kura_last_editor` (remplace `updated_by`). Toute clé `kura_*` est refusée aux agents. `created` / `updated` inchangés.
- `read_note` : front matter sans les clés `kura_*`, champ `category` (catégorie qui fait foi). Le classifier reçoit en plus `hash` et un bloc `kura`.
- Sorties des outils : `sensitivity` devient `category` ; dans `list_changes`, `updated_by` devient `last_editor`. `create_note` n'a plus d'argument `sensitivity`.
- Capacité **Classement** : lecture de toutes les catégories et de « Non classée », aucun autre droit (rôle et jeton dédiés). `set_category` est remplacé par `set_classification`, qui n'écrit ni `updated` ni `kura_last_editor`.
- Catégorie remplacée : la nouvelle catégorie fait foi pour les droits.
- Une note sans front matter est non classée (visible du seul rôle « Non classée ») au lieu d'être invisible ; la première écriture crée son front matter.
- Catégories : description jusqu'à 10 000 caractères (500 avant), champ multiligne, aperçu sur deux lignes dans la liste (E69).

### Migration
- 0005 : droit `meta` dans les rôles (donné là où il y avait `write`), colonnes du classifier dans l'index, réindexation complète.
- Les notes qui n'ont que `sensitivity:` sont non classées jusqu'à leur reprise par l'ajout automatique du front matter (à activer après le T-FS).

## [0.5.1] - 2026-12-04

### Modifié
- Interface revue sur toutes les pages (iPad 820 / 1180 px et desktop) : textes d'explication déplacés dans les bulles « i » (titres de page et de section), formulaires plus larges que hauts, champs alignés (E68).
- Fenêtres : plus larges, bouton × de fermeture, fermeture par clic hors de la fenêtre.
- Administration : Vault | Gardien puis Réseau | Quotas côte à côte, mot de passe sur une ligne, statut « non appliqués » des CIDR en étiquette.
- Jetons : actions rares (Suspendre, Rotation, Révoquer) dans un menu « ⋯ », expiration sous « Dernière utilisation ».
- Aperçu : tuiles et test de chemin sur une ligne, colonne « Catégorie » avec libellés, filtres Filtrer / Effacer comme l'audit.
- Arborescence : libellés des catégories, cartes d'incohérences côte à côte. Audit : commit court (7 caractères), type non dupliqué dans le détail.
- Tableau de bord : sous-titres des tuiles non tronqués, six tuiles en 3 × 2 sur tablette.

## [0.5.0] - 2026-12-04

### Ajouté
- **Rôles** : droits par catégorie (Lecture, Écriture, Création, Déplacement, Suppression), ligne « Non classée », capacités Arborescence et Classement ; un jeton porte plusieurs rôles (union). Écran Rôles (E61).
- **Gardien du front matter** : `id`, `sensitivity`, `agent_edit`, `created`, `updated`, `updated_by` et des champs réglables ne sont jamais modifiables par un agent (E62).
- Outils `set_category` et `set_folder_category`, réservés au classifier (capacité Classement) (E62).
- Outils `move_note` et `delete_note` (corbeille `.trash/`) ; création de sous-dossiers (capacité Arborescence, jamais au premier niveau) (E64).
- Outil `list_changes(hours)` : notes et dossiers créés, modifiés, déplacés, supprimés (E64).
- Outils `backlinks` et `broken_links` (E65).
- Outil `get_coherence_rules`, champ `guidance` dans les réponses, `docs/COHERENCE.md` généré (`make docs`) (E66).
- Catégories : libellé modifiable, nom technique proposé depuis le libellé ; écran en tableau avec fenêtre d'édition (E60).

### Modifié
- `create_note` : la note hérite de la catégorie de son dossier (sinon non classée) ; un agent ne choisit plus la catégorie (E62).
- `created` / `updated` écrits au format `JJ-MM-AAAA HH:mm`, heure locale (E63).
- Noms de catégories comparés sans la casse ; catégories initiales renommées en Title-Case, notes inchangées (E60).
- Jetons : les catégories et droits 0.4 sont convertis en un rôle « Jeton <nom> » (migration 0004, E67).
- `whoami` renvoie rôles, droits par catégorie et capacités ; `list_categories` les droits du jeton.

## [0.4.0] - 2026-12-03

### Ajouté
- **API REST** `/api/v1/tools` (port des agents) : mêmes outils, droits et audit que le MCP, qui l'appelle (E55, `docs/API.md`).
- **Catalogue des catégories** tenu par Kura : écran Catégories (créer, décrire, niveau visuel, « remplacée par », supprimer si inutilisée) ; outil `list_categories` (E50).
- **Arborescence** : catégorie de dossier héritée, outil `list_folders`, rapport d'incohérences (E53).
- `create_note(folder=…)` : l'agent crée dans le dossier de son choix, dans ses droits (E52).
- **Inbox des agents** : compteur et alerte au-delà d'un seuil réglable (E56).
- **Telegram** (désactivé par défaut) : alertes et rapport hebdomadaire d'anomalies (E57).
- Bulles d'aide « i » sur tous les réglages (E58).
- Audit : canal `mcp` / `api`.

### Modifié
- La liste des catégories n'est plus figée dans le code (migration 0003 ; contenu initial inchangé).
- Menu sur sa propre ligne sous 1000 px (E59).

## [0.3.1] - 2026-12-02
### Modifié
- Admin sur iPad : champs harmonisés, formulaires plus horizontaux, lignes par page de l'audit.

## [0.3.0] - 2026-12-02
### Ajouté
- Sources annexes, refonte de l'admin, thème clair/sombre, tableau de bord, fuseau horaire.

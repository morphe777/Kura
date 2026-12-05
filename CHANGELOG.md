# Changelog

Format [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/), versions [SemVer](https://semver.org/lang/fr/).
Détail des choix : `docs/ECARTS.md`.

## [Non publié]

### Modifié
- Catégories : description jusqu'à 10 000 caractères (500 avant), saisie dans un champ multiligne ; `list_categories` la renvoie entière au classifier. Aperçu sur deux lignes dans la liste (E69).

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

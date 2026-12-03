# Changelog

Format [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/), versions [SemVer](https://semver.org/lang/fr/).
Détail des choix : `docs/ECARTS.md`.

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

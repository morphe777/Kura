"""Bulles d'aide « i » des écrans de configuration (E58) : SOURCE UNIQUE des textes.

Mini-syntaxe (le texte est échappé avant mise en forme) :
- ``**gras**``, ``*italique*``, ``` `code` ``` (police à chasse fixe : formules, valeurs, globs) ;
- une ligne qui commence par ``- `` est une puce.
Règle d'écriture : succinct. Une phrase pour dire à quoi sert le réglage, puis l'essentiel en puces.
"""

from __future__ import annotations

import html
import re

HELP: dict[str, str] = {
    # -- Administration : vault ---------------------------------------------------------
    "extra_excludes": "Dossiers ou fichiers **jamais lus** par Kura, en plus des exclusions intégrées.\n"
    "- Un glob par ligne, ex. `Brouillons/**`\n"
    "- Appliqué à toutes les sources\n"
    "- Pas pour les archives : elles ne seraient plus trouvables du tout (voir *Archives*)",
    "archive_dirs": "Dossiers **archivés** : lisibles, mais absents de la recherche courante des agents.\n"
    "- `search_notes` cherche dans les notes actives, `search_archives` dans ces dossiers seulement\n"
    "- Un glob par ligne, ex. `4. Archives/**`, ou `**/Archives/**` pour tous les dossiers de ce nom\n"
    "- Ne change aucun droit",
    "obsidian_name": "Nom du vault **tel qu'Obsidian l'affiche**.\n"
    "- Ajoute un lien `obsidian://` aux réponses données aux agents\n"
    "- Vide : pas de lien",
    "guide_path": "Note des **règles d'usage** servie aux agents par `get_guide`.\n"
    "- Chemin depuis la racine du vault, ex. `9. System/_Agents.md`\n"
    "- **Lisible par tous les jetons**, quels que soient leurs droits\n"
    "- Vide ou note absente : le guide à la racine est servi",
    "projects_root": "Dossier où `create_project` range les projets : `dossier / domaine / projet`.\n"
    "- Il doit **déjà exister** dans le vault\n"
    "- Les **domaines viennent de Memento** : rien à régler ici\n"
    "- Un domaine nouveau crée son dossier ; un domaine renommé dans Memento ne renomme pas le dossier",
    "templates_dir": "Dossier des **modèles** de notes, utilisé par `create_project` et `get_template`.\n"
    "- Les agents les lisent avec leurs propres droits",
    "inbox_dir": "Dossier où arrivent les notes créées **sans dossier précisé**.\n"
    "- Les agents doivent plutôt choisir le bon dossier (`list_folders`)\n"
    "- Créé s'il manque",
    "inbox_alert_threshold": "Nombre de notes en attente dans l'Inbox **au-delà duquel** une alerte est levée.\n"
    "- Alerte : `nb notes > seuil`\n"
    "- Vérifié toutes les 10 min, envoyé sur Telegram si activé",
    "rescan_seconds": "Fréquence du **scan de l'index** : Kura repère les notes ajoutées, modifiées ou supprimées "
    "hors de Kura (Obsidian, iCloud).\n"
    "- Seuls les fichiers modifiés sont relus : un scan coûte quelques millisecondes\n"
    "- Plus court : une édition dans Obsidian est vue plus vite par les agents\n"
    "- Appliqué sans redémarrage ; valeur par défaut : `rescan_seconds` de `config.toml`\n"
    "- Pied de page : ✓ si le dernier scan est passé sans erreur, ✗ sinon",
    # -- Administration : réseau --------------------------------------------------------
    "agent_cidrs": "Réseaux autorisés à appeler `/mcp` et `/api`.\n"
    "- Un CIDR par ligne, ex. `198.51.100.0/24`\n"
    "- *Appliqué seulement si* les contrôles IP sont actifs (Administration › Réseau)",
    "admin_cidrs": "Réseaux autorisés à ouvrir l'administration.\n"
    "- Un CIDR par ligne\n"
    "- *Appliqué seulement si* les contrôles IP sont actifs (Administration › Réseau)\n"
    "- Kura refuse une liste qui vous exclurait",
    # -- Administration : quotas --------------------------------------------------------
    "rate_per_min": "Appels d'outils **par minute** et par jeton (valeur par défaut).\n"
    "- Au-delà : `rate_limited` + `retry_after`",
    "rate_per_day": "Appels d'outils **par jour** et par jeton (valeur par défaut).",
    "bytes_per_hour": "Volume de réponses **par heure** et par jeton, en octets.\n"
    "- Ex. `2000000` = 2 Mo\n"
    "- Freine l'aspiration du vault",
    "breaker_notes": "**Coupe-circuit anti-siphon** : suspend le jeton qui lit trop de notes distinctes.\n"
    "- Score : `lecture = 1`, `extrait de recherche = 0,25`\n"
    "- Suspendu si `score > seuil` sur la fenêtre",
    "breaker_window_min": "Durée (minutes) sur laquelle le coupe-circuit compte les notes distinctes.",
    "audit_retention_days": "Durée de conservation du journal d'audit, en jours.\n"
    "- **30 minimum** (journal en ajout seul)",
    # -- Administration : Telegram ------------------------------------------------------
    "telegram_enabled": "Active l'envoi vers Telegram : **seul appel sortant** de Kura.\n"
    "- Rien d'autre ne sort : ni note, ni chemin",
    "telegram_bot_token": "Jeton du bot, donné par *@BotFather* (`/newbot`).\n"
    "- Format `123456789:ABC…`\n"
    "- Stocké en base, **jamais réaffiché**\n"
    "- Laisser vide pour le garder",
    "telegram_chat_id": "Destinataire des messages.\n"
    "- Votre identifiant (nombre) : écrire au bot, puis lire `chat.id` dans `getUpdates`\n"
    "- Ou un canal : `@nom_du_canal`",
    "telegram_alerts": "Envoie **chaque nouvelle alerte** (regroupées, au plus une fois par minute).",
    "telegram_report": "Rapport **hebdomadaire** des anomalies sur 7 jours.\n"
    "- Alertes, refus, débit, Inbox, notes non classées, incohérences de dossiers, conflits, git",
    "report_slot": "Jour et heure d'envoi du rapport, **heure du conteneur** (`TZ`).\n"
    "- Envoyé au premier passage après ce moment (toutes les 15 min)\n"
    "- En cas d'échec : relancé, et le 1er échec lève une alerte",
    # -- Catégories ---------------------------------------------------------------------
    "category_name": "Valeur écrite dans `kura_category:` des notes, en anglais, ex. `Security-Sensitive`.\n"
    "- Proposé depuis le libellé : accents retirés, une majuscule par mot\n"
    "- Comparé **sans tenir compte de la casse**\n"
    "- **Figé** une fois créé",
    "category_label": "Nom affiché partout, ex. *Sécurité Sensible*.\n- Modifiable à tout moment",
    "category_description": (
        "Définition de la catégorie, transmise telle quelle au classifier et aux agents (list_categories) : "
        "ce qu'elle contient, ce qu'elle exclut, exemples, cas limites. 10 000 caractères max. "
        "Une définition, pas des consignes."
    ),
    "category_level": "Niveau **visuel** de sensibilité (couleur, tri).\n"
    "- `0` Public → `4` Critique\n"
    "- *Ne donne aucun droit* : les droits viennent des rôles",
    "category_ai_hidden": "**Aucune IA ne sait que cette catégorie existe**, quels que soient ses rôles "
    "(Classy compris).\n"
    "- Ses notes et les dossiers qui la portent (avec tout leur contenu) n'existent pas pour les jetons\n"
    "- Son nom n'apparaît nulle part côté IA ; elle n'a pas de ligne dans les droits des rôles\n"
    "- Un secret va d'abord dans un gestionnaire de secrets : cette case n'est qu'un filet",
    "category_replaced_by": "Pour **renommer** : créer la nouvelle catégorie, puis indiquer ici qu'elle remplace "
    "l'ancienne.\n"
    "- L'outil de classement migre les notes (`list_categories` → `replaced_by`)\n"
    "- Supprimer l'ancienne quand plus rien ne l'utilise",
    # -- En-têtes de page (texte d'explication, revue UI 0.5.1) -------------------------
    "page_categories": "Kura **tient** la liste des catégories ; seul le **classifier** les attribue aux notes.\n"
    "- Les droits se donnent par **rôle**\n"
    "- Le niveau est **visuel**, sans effet sur les droits\n"
    "- Les agents lisent cette liste avec `list_categories`",
    "page_roles": "Un rôle donne des **droits par catégorie** et des **capacités**.\n"
    "- Droits : Lecture, Écriture, Métadonnées, Création, Déplacement, Suppression\n"
    "- Capacités : Arborescence, Classement\n"
    "- Un jeton porte un ou plusieurs rôles : ses droits sont leur **union**\n"
    "- Résumé : `L` Lecture, `É` Écriture, `M` Métadonnées, `C` Création, `D` Déplacement, `S` Suppression\n"
    "- Fournis à l'installation, modifiables : **Classifier** (seul rôle du jeton du classifier), **Lecteur**, "
    "**Rédacteur**, **Rangement** (catégories de niveau 1 et 2)",
    "page_folders": "Les agents voient le **nom** d'un dossier s'ils lisent sa catégorie (propre ou héritée), "
    "ou s'il contient une note visible.\n"
    "- Ils y créent leurs notes : `list_folders`, `create_note(folder=…)`\n"
    "- La catégorie d'un dossier ne filtre **aucune** note : la note créée en hérite, et elle sert à repérer les "
    "incohérences",
    "folders_table": "Catégorie **propre** au dossier, ou **héritée** du dossier parent (*(héritée)*).",
    "unclassified_folders": "Dossiers sans catégorie, ni propre ni héritée.\n"
    "- Leur nom n'est visible que des jetons qui y voient déjà une note",
    "page_unclassified": "Notes invisibles pour tous les agents (*deny by default*), sauf ceux qui ont un droit sur "
    "**Non classée** (le classifier) :\n"
    "- front matter invalide\n"
    "- `kura_category` absente ou hors catalogue (une note sans front matter n'a pas de catégorie)\n"
    "- À classer par le classifier ou dans Obsidian",
    "page_audit": "Journal **append-only** : ni modifiable ni effaçable avant la durée de rétention.\n"
    "- Les arguments sont gardés **sans le contenu** des notes",
    "page_conflicts": "Contradictions remontées par les agents (`flag_conflict`). Kura les trace, l'humain tranche.",
    "page_preview": "Calculé avec **le même moteur de politique** que le serveur : ce que vous voyez ici est "
    "exactement ce que le jeton voit.",
    "settings_vault": "Les exclusions affichées sont **intégrées** ou déclarées dans `config.toml` : toujours actives.",
    "settings_guardian": "Champs du front matter **jamais modifiables** par un agent (noyau fixe affiché).\n"
    "- Toute clé `kura_*` est gérée par Kura : aucun agent ne la crée, la modifie ou la supprime\n"
    "- Kura écrit lui-même `created`, `updated` (format `JJ-MM-AAAA HH:mm`) et `kura_last_editor`\n"
    "- Seul le classifier pose le classement (`set_classification`) : `kura_category`, `kura_confidence`, "
    "`kura_class_source`, `kura_classified_at`",
    "settings_network": "Contrôles IP de Kura : CIDR agents (port MCP) et CIDR admin (port admin).\n"
    "- Appliqués seulement si la case est cochée ; secours : `kura admin network-off`\n"
    "- Noms d'hôte, ports et TLS : `config.toml`, redémarrage requis",
    "ip_controls": "Refuse les connexions dont l'**IP retenue** est hors des CIDR.\n"
    "- Derrière Docker Desktop, l'IP de la connexion est celle de la passerelle, la même pour tous : "
    "déclarer le reverse proxy dans *Proxys de confiance*\n"
    "- Refusé si vous seriez vous-même coupé de l'administration",
    "trusted_proxies": "IP (ou CIDR) **vues par Kura** pour une connexion du reverse proxy, ex. `192.168.65.1` "
    "sous Docker Desktop.\n"
    "- Pour ces connexions seulement, l'IP retenue est lue dans `X-Forwarded-For` (dernière adresse "
    "hors proxys)\n"
    "- **Sûr seulement si** `pf` réserve les ports de Kura au reverse proxy : sinon un client pourrait "
    "écrire lui-même cet en-tête",
    "settings_sources": "Une source est un dossier du Mac servi aux agents sous le préfixe `nom:`.\n"
    "- Depuis l'admin : sous-dossier de `/mnt/sources`, **lecture seule**, servi après **redémarrage**\n"
    "- Les jetons ne voient une source que si elle est cochée dans leur fiche\n"
    "- Sources en écriture : `config.toml` (`[[sources]]`, avec un dépôt git)",
    "new_source_folder": "Sous-dossier de `/mnt/sources`, le dossier parent monté dans le compose.",
    "new_source_name": "Préfixe des chemins, ex. `docs` → `docs:guides/x.md`.\n"
    "- 2 à 32 caractères : minuscules, chiffres, `-` et `_`\n- Figé une fois servi : les jetons y font référence",
    "new_source_category": "Catégorie donnée aux notes **sans** `kura_category`.\n"
    "- Le classifier ne peut pas écrire dans une source en lecture seule\n"
    "- Sans catégorie par défaut, ces notes restent **non classées** (invisibles sauf droit sur « Non classée »)",
    "settings_quotas": "Valeurs **par défaut**, surchargeables jeton par jeton.",
    "settings_watch": "Repère un agent qui **recoupe** beaucoup d'informations anodines, sous le seuil du "
    "coupe-circuit.\n"
    "- Toutes les 10 min, d'après l'audit (lectures de notes entières), pour chaque jeton actif\n"
    "- Seuil dépassé : **alerte** (et Telegram s'il est activé), jamais de suspension\n"
    "- Le jeton du classifier est exclu : il lit tout par construction\n"
    "- **0 = coupé** (défaut)",
    "watch_notes_day": "Alerte si un jeton lit **plus de** ce nombre de notes différentes en 24 h. 0 = coupé.",
    "watch_notes_week": "Alerte si un jeton lit **plus de** ce nombre de notes différentes en 7 jours : "
    "l'aspiration lente. 0 = coupé.",
    "watch_folders_hour": "Alerte si un jeton lit dans **plus de** ce nombre de dossiers différents en 1 h : "
    "un agent normal reste dans son domaine. 0 = coupé.",
    "watch_categories_hour": "Alerte si un jeton lit dans **plus de** ce nombre de catégories différentes "
    "en 1 h. 0 = coupé.",
    "password_new": "**14 caractères** minimum. Une phrase de passe est plus simple à retenir.",
    # -- Rôles -------------------------------------------------------------------------
    "role_name": "Nom du rôle, ex. *Classifier* ou *Lecteur technique*.",
    "role_description": "À quoi sert le rôle, pour s'en souvenir.",
    "role_rights": "Droits **par catégorie** :\n"
    "- **Lecture** : chercher, lister, lire\n"
    "- **Écriture** : modifier le corps de la note\n"
    "- **Métadonnées** : modifier le front matter (hors clés `kura_*`)\n"
    "- **Création** : créer une note qui aura cette catégorie\n"
    "- **Déplacement**, **Suppression** (corbeille `.trash`)\n"
    "- Écriture, Métadonnées, Déplacement, Suppression ajoutent la Lecture\n"
    "- *Non classée* : notes sans catégorie (le classifier en a besoin)",
    "role_caps": "Capacités globales :\n"
    "- **Arborescence** : créer des sous-dossiers (jamais au 1er niveau)\n"
    "- **Classement** : poser le classement d'une note, la catégorie d'un dossier — *le classifier seulement*\n"
    "- Classement donne la **lecture de toutes les catégories** et ne se combine avec **aucun autre droit** "
    "(rôle et jeton dédiés)",
    # -- Gardien du front matter -------------------------------------------------------
    "auto_frontmatter": "Kura complète **lui-même** le front matter des notes écrites dans Obsidian :\n"
    "- ajoute `kura_id` (crée le front matter s'il manque)\n"
    "- reprend les anciennes clés : `sensitivity` → `kura_category`, `id` → `kura_id`, `agent_edit` → "
    "`kura_agent_edit`, `updated_by` → `kura_last_editor`\n"
    "- seulement les notes **inchangées depuis 5 min**, 50 par minute, un commit git par passage\n"
    "- tient les **dates** : pose `created` s'il manque, et `updated` s'il manque ou si la note a été "
    "modifiée hors de Kura (date du fichier) ; dossier des modèles exclu\n"
    "- ne touche jamais au corps\n"
    "- **Prérequis** : T-FS réussi (Kura écrit dans le vault)",
    "protected_fields": "Champs du front matter qu'**aucun agent** ne peut modifier, en plus du noyau fixe.\n"
    "- Un nom de champ par ligne, ex. `status`\n"
    "- Le classifier passe aussi par cette règle",
    # -- Arborescence -------------------------------------------------------------------
    "folder_category": "Catégorie du dossier, **héritée** par ses sous-dossiers.\n"
    "- Rend le **nom** du dossier visible aux jetons de cette catégorie (pour y créer des notes)\n"
    "- Ne filtre *aucune* note\n"
    "- Sert à signaler les notes d'une autre catégorie",
    # -- Jeton --------------------------------------------------------------------------
    "token_name": "Identifiant unique, ex. `ava@claude`.\n- Lettres, chiffres, `. _ @ + -`",
    "token_agent": "Agent qui utilise le jeton (ex. *Claude Code*).",
    "token_llm": "Modèle derrière l'agent (information, pour l'audit).",
    "token_description": "Usage du jeton, pour s'en souvenir.",
    "token_roles": "Rôles portés par ce jeton : ses droits sont l'**union** des rôles cochés.\n"
    "- Aucun rôle = aucun accès\n"
    "- `L` Lecture, `É` Écriture, `M` Métadonnées, `C` Création, `D` Déplacement, `S` Suppression\n"
    "- Tout droit au-delà de la Lecture exige le **T-FS** (`tests/tfs/README.md`)\n"
    "- Jeton du classifier : le seul rôle **Classifier**\n"
    "- Les rôles se gèrent dans *Rôles*",
    "token_sources": "Sources (vault et dossiers annexes) que ce jeton peut voir.\n"
    "- *Deny by default* : une source non cochée est invisible\n"
    "- Chemin d'une source annexe : `nom:dossier/note.md`",
    "token_cidrs": "Réseaux d'où ce jeton est accepté. Vide = tous.\n"
    "- *Appliqué seulement si* les contrôles IP sont actifs (Administration › Réseau)",
    "token_expires": "Date d'expiration. Vide = sans expiration.\n- Recommandé : 90 jours",
    "token_path_allow": "Limite le jeton à ces dossiers. Vide = tout le vault (dans ses catégories).\n"
    "- Un glob par ligne, ex. `1. Projects/**`\n"
    "- Autre source : `docs:guides/**`",
    "token_folder_pick": "Choix rapide parmi les dossiers du vault.\n"
    "- *Cmd/Ctrl-clic* pour en choisir plusieurs\n"
    "- Ajoutés aux globs (`dossier/**`) à l'enregistrement",
    "token_path_deny": "Retire ces dossiers de ce qui est autorisé.\n- Ex. `Journal/**`",
    "token_projects": "Limite aux notes portant **au moins un** de ces projets (`projects:`). Vide = pas de limite.",
    "token_quotas": "Surcharge des quotas par défaut (Administration) pour ce jeton.\n"
    "- Vide = valeur par défaut, affichée en gris",
}

_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITAL = re.compile(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])")


def _inline(text: str) -> str:
    parts = _CODE.split(html.escape(text, quote=False))
    out = []
    for i, part in enumerate(parts):
        if i % 2:
            out.append(f"<code>{part}</code>")
        else:
            out.append(_ITAL.sub(r"<em>\1</em>", _BOLD.sub(r"<strong>\1</strong>", part)))
    return "".join(out)


def render(key: str) -> str:
    """Texte d'aide → HTML sûr (spans uniquement : il vit dans un ``<label>``)."""
    raw = HELP.get(key)
    if raw is None:
        raise KeyError(f"aide manquante : {key}")
    lines = []
    for line in raw.split("\n"):
        if line.startswith("- "):
            lines.append(f'<span class="li">{_inline(line[2:])}</span>')
        else:
            lines.append(f'<span class="p">{_inline(line)}</span>')
    return "".join(lines)  # texte échappé ci-dessus, balises fixes : inséré tel quel par le front

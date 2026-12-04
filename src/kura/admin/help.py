"""Bulles d'aide « i » des écrans de configuration (docs/ECARTS.md E58) : SOURCE UNIQUE des textes.

Mini-syntaxe (le texte est échappé avant mise en forme) :
- ``**gras**``, ``*italique*``, ``` `code` ``` (police à chasse fixe : formules, valeurs, globs) ;
- une ligne qui commence par ``- `` est une puce.
Règle d'écriture : succinct. Une phrase pour dire à quoi sert le réglage, puis l'essentiel en puces.
"""

from __future__ import annotations

import html
import re

from markupsafe import Markup

HELP: dict[str, str] = {
    # -- Administration : vault ---------------------------------------------------------
    "extra_excludes": "Dossiers ou fichiers **jamais lus** par Kura, en plus des exclusions intégrées.\n"
    "- Un glob par ligne, ex. `Archives/**`\n"
    "- Appliqué à toutes les sources",
    "inbox_dir": "Dossier où arrivent les notes créées **sans dossier précisé**.\n"
    "- Les agents doivent plutôt choisir le bon dossier (`list_folders`)\n"
    "- Créé s'il manque",
    "inbox_alert_threshold": "Nombre de notes en attente dans l'Inbox **au-delà duquel** une alerte est levée.\n"
    "- Alerte : `nb notes > seuil`\n"
    "- Vérifié toutes les 10 min, envoyé sur Telegram si activé",
    # -- Administration : réseau --------------------------------------------------------
    "agent_cidrs": "Réseaux autorisés à appeler `/mcp` et `/api`.\n"
    "- Un CIDR par ligne, ex. `198.51.100.0/24`\n"
    "- *Appliqué seulement si* `trust_source_ip = true`",
    "admin_cidrs": "Réseaux autorisés à ouvrir l'administration.\n"
    "- Un CIDR par ligne\n"
    "- *Appliqué seulement si* `trust_source_ip = true`\n"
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
    "category_name": "Valeur écrite dans `sensitivity:` des notes, en anglais, ex. `Security-Sensitive`.\n"
    "- Proposé depuis le libellé : accents retirés, une majuscule par mot\n"
    "- Comparé **sans tenir compte de la casse**\n"
    "- **Figé** une fois créé",
    "category_label": "Nom affiché partout, ex. *Sécurité Sensible*.\n- Modifiable à tout moment",
    "category_description": "Ce que la catégorie contient : aide l'outil de classement et les agents à choisir.",
    "category_level": "Niveau **visuel** de sensibilité (couleur, tri).\n"
    "- `0` Public → `4` Critique\n"
    "- *Ne donne aucun droit* : les droits viennent des rôles",
    "category_replaced_by": "Pour **renommer** : créer la nouvelle catégorie, puis indiquer ici qu'elle remplace "
    "l'ancienne.\n"
    "- L'outil de classement migre les notes (`list_categories` → `replaced_by`)\n"
    "- Supprimer l'ancienne quand plus rien ne l'utilise",
    # -- Rôles -------------------------------------------------------------------------
    "role_name": "Nom du rôle, ex. *Classifier* ou *Lecteur technique*.",
    "role_description": "À quoi sert le rôle, pour s'en souvenir.",
    "role_rights": "Droits **par catégorie** :\n"
    "- **Lecture** : chercher, lister, lire\n"
    "- **Écriture** : modifier le contenu et les métadonnées\n"
    "- **Création** : créer une note qui aura cette catégorie\n"
    "- **Déplacement**, **Suppression** (corbeille `.trash`)\n"
    "- Écriture, Déplacement, Suppression ajoutent la Lecture\n"
    "- *Non classée* : notes sans catégorie (le classifier en a besoin)",
    "role_caps": "Capacités globales :\n"
    "- **Arborescence** : créer des sous-dossiers (jamais au 1er niveau)\n"
    "- **Classement** : changer la catégorie d'une note ou d'un dossier — *le classifier seulement*",
    # -- Gardien du front matter -------------------------------------------------------
    "protected_fields": "Champs du front matter qu'**aucun agent** ne peut modifier, en plus du noyau fixe.\n"
    "- Un nom de champ par ligne, ex. `status`\n"
    "- Le classifier passe aussi par cette règle (sauf `sensitivity` via `set_category`)",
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
    "- Les rôles se gèrent dans *Rôles*",
    "token_categories": "Catégories de notes **visibles** par ce jeton.\n"
    "- Rien de coché = rien de visible\n"
    "- Une note sans catégorie reste invisible pour tous",
    "token_rights": "- **Lecture** : chercher, lister, lire\n"
    "- **Écriture** : modifier les notes visibles (`agent_edit` ≠ false)\n"
    "- **Création** : créer des notes (dossier choisi via `list_folders`)",
    "token_sources": "Sources (vault et dossiers annexes) que ce jeton peut voir.",
    "token_cidrs": "Réseaux d'où ce jeton est accepté. Vide = tous.\n"
    "- *Appliqué seulement si* `trust_source_ip = true`",
    "token_expires": "Date d'expiration. Vide = sans expiration.\n- Recommandé : 90 jours",
    "token_path_allow": "Limite le jeton à ces dossiers. Vide = tout le vault (dans ses catégories).\n"
    "- Un glob par ligne, ex. `1. Projects/**`\n"
    "- Autre source : `docs:guides/**`",
    "token_folder_pick": "Choix rapide parmi les dossiers du vault.\n"
    "- *Cmd/Ctrl-clic* pour en choisir plusieurs\n"
    "- Ajoutés aux globs (`dossier/**`) à l'enregistrement",
    "token_path_deny": "Retire ces dossiers de ce qui est autorisé.\n- Ex. `Journal/**`",
    "token_projects": "Limite aux notes portant **au moins un** de ces projets (`projects:`). Vide = pas de limite.",
    "token_quotas": "Surcharge des quotas par défaut (Administration) pour ce jeton. Vide = valeur par défaut.",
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


def render(key: str) -> Markup:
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
    return Markup("".join(lines))  # noqa: S704 - texte échappé ci-dessus, balises fixes

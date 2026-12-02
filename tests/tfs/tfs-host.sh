#!/bin/bash
# Test T-FS, côté HÔTE (docs/specs/06). À lancer AVANT toute mise en service, sur un
# DOSSIER DE TEST dans iCloud Drive monté comme /vault d'une stack de test — JAMAIS le vrai vault.
#
#   Terminal 1 (hôte)      : tests/tfs/tfs-host.sh "<dossier de test>" [--git-dir <git-dir de test>] [--auto]
#   Terminal 2 (conteneur) : docker exec -it kura-mcp kura selftest fs --dir /vault [--git-dir /git] \
#                              [--rescan-copy /vault-copy]
#
# --auto : simule l'édition Obsidian de l'étape 2 (tests automatisés uniquement ; pour le vrai
#          T-FS, éditer la note dans Obsidian).
# Compatible bash 3.2 (macOS). Aucune dépendance hors outils de base (perl pour l'horodatage).
set -euo pipefail

usage() { echo "usage: $0 <dossier-de-test> [--git-dir DIR] [--auto] [--rounds N] [--timeout S]" >&2; exit 2; }
[ $# -ge 1 ] || usage
DIR=$1; shift
GITDIR=""; AUTO=0; ROUNDS=20; TIMEOUT=1800
while [ $# -gt 0 ]; do
  case "$1" in
    --git-dir) GITDIR=$2; shift 2 ;;
    --auto) AUTO=1; shift ;;
    --rounds) ROUNDS=$2; shift 2 ;;
    --timeout) TIMEOUT=$2; shift 2 ;;
    *) usage ;;
  esac
done

[ -d "$DIR" ] || { echo "dossier introuvable : $DIR" >&2; exit 2; }
# Garde-fou : un dossier qui ressemble à un vrai vault (beaucoup de notes) est refusé.
N=$(find "$DIR" -name '*.md' -not -path '*/kura-selftest/*' 2>/dev/null | head -n 51 | wc -l | tr -d ' ')
if [ "$N" -gt 50 ]; then
  echo "REFUS : $DIR contient plus de 50 notes — utiliser un dossier de TEST, jamais le vrai vault." >&2
  exit 2
fi

BASE="$DIR/kura-selftest"
CTL="$BASE/ctl"
mkdir -p "$CTL"
# Nouvelle session : le marqueur n'est recréé qu'une fois tout prêt (le conteneur l'attend).
rm -f "$BASE/.marker" "$CTL"/* "$BASE/from-container.md"
printf '# Note de test T-FS\n' > "$BASE/note.md"
printf '# Éditer cette note dans Obsidian (étape 2)\n' > "$BASE/obsidian.md"
touch "$BASE/.marker"

if [ -n "$GITDIR" ]; then
  if [ ! -d "$GITDIR" ] || [ -z "$(ls -A "$GITDIR" 2>/dev/null)" ]; then
    git init --quiet --bare "$GITDIR"
    git --git-dir="$GITDIR" config kura.selftest true
  elif [ "$(git --git-dir="$GITDIR" config --get kura.selftest || true)" != "true" ]; then
    echo "REFUS : $GITDIR n'est pas un dépôt de test créé par ce script." >&2
    exit 2
  fi
fi

now() { perl -MTime::HiRes=time -e 'printf "%.3f", time'; }
put() { printf '%s' "$2" > "$CTL/.$1.tmp"; mv "$CTL/.$1.tmp" "$CTL/$1"; }
wait_for() {
  local f="$CTL/$1" waited=0
  while [ ! -f "$f" ]; do
    sleep 0.05; waited=$((waited + 1))
    if [ $waited -gt $((TIMEOUT * 20)) ]; then echo "délai dépassé en attendant $1" >&2; exit 1; fi
  done
}
sha() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }

echo "Prêt. Le conteneur de test (stack kura-tfs, ou : kura selftest fs --dir <montage>) prend le relais."

# 1. modifications en place
i=1
while [ $i -le "$ROUNDS" ]; do
  wait_for "ready$i"
  printf 'x' >> "$BASE/note.md"
  put "r$i" "$(wc -c < "$BASE/note.md" | tr -d ' ')"
  i=$((i + 1))
done
echo "Étape 1 : $ROUNDS modifications en place faites."

# 2. édition « Obsidian »
wait_for s2-ready
if [ $AUTO -eq 1 ]; then
  printf '\nÉdition simulée.\n' >> "$BASE/obsidian.md"
  put s2-saved "$(now)"
else
  echo ">>> Étape 2 : ouvrir kura-selftest/obsidian.md dans Obsidian, ajouter une ligne, attendre l'enregistrement."
fi

# 3. fichier écrit par le conteneur
wait_for s3
F="$BASE/from-container.md"
if [ ! -f "$F" ]; then put s3-host "fichier absent côté hôte"
elif [ "$(sha "$F")" != "$(cat "$CTL/s3")" ]; then put s3-host "contenu différent côté hôte"
elif [ ! -r "$F" ] || [ ! -w "$F" ]; then put s3-host "fichier non lisible/inscriptible par l'utilisateur hôte ($(ls -l "$F"))"
else
  printf '\nRééditée par l hôte.\n' >> "$F"
  put s3-host ok
fi

# 4. git
if [ -n "$GITDIR" ]; then
  wait_for s4
  put s4-host "$(git --git-dir="$GITDIR" log -1 --format=%H 2>/dev/null || echo absent)"
fi

wait_for done
RES=$(cat "$CTL/done")
echo "Résultat conteneur : $RES"
echo "À vérifier à la main : Obsidian relit et réédite kura-selftest/from-container.md, et iCloud le propage sur l'iPad."
[ "$RES" = "OK" ]

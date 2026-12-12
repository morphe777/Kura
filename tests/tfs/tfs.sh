#!/bin/bash
# Test T-FS (docs/specs/06) en UNE commande, dans le Terminal du Mac mini (là où tournent Docker et iCloud) :
#
#   bash <(docker run --rm --entrypoint cat morphe777/kura:<version> /app/tfs.sh)
#
# Le script :
#   1. crée le dossier de test « Kura-TFS » à côté du vault, dans iCloud (jamais le vrai vault) ;
#   2. lance lui-même un conteneur Kura de test (même image que kura-mcp), sans Portainer ;
#   3. te demande UNE action : taper une ligne dans une note, dans Obsidian ;
#   4. affiche OK ou FAIL, puis supprime le conteneur et le dépôt git de test.
#
# Options : --dir <dossier de test>  --image <image>  (par défaut : image de kura-mcp, sinon morphe777/kura:latest)
#
# Mode « hôte seul » (tests automatisés : le conteneur est lancé à part, avec kura selftest fs) :
#   tfs.sh --host-only <dossier> [--git-dir D] [--auto] [--rounds N] [--timeout S]
#
# --auto : simule l'édition Obsidian (tests automatisés uniquement).
# --as-host-user : conteneur lancé avec l'uid de l'hôte (tests sous Linux ; sur Mac, Docker Desktop s'en charge).
# Compatible bash 3.2 (macOS). Outils de base uniquement ; perl pour --auto. Aucun git requis sur le Mac.
set -euo pipefail

NAME=kura-tfs
HOST_ONLY=0; DIR=""; GITDIR=""; IMAGE=""; AUTO=0; ROUNDS=20; TIMEOUT=900; AS_HOST_USER=0
TMPGIT=""

usage() {
  echo "usage : $0 [--dir D] [--image I]   |   $0 --host-only <dossier> [--git-dir D] [--auto] [--rounds N] [--timeout S]" >&2
  exit 2
}
while [ $# -gt 0 ]; do
  case "$1" in
    --host-only) HOST_ONLY=1; [ $# -ge 2 ] || usage; DIR=$2; shift 2 ;;
    --dir) [ $# -ge 2 ] || usage; DIR=$2; shift 2 ;;
    --git-dir) [ $# -ge 2 ] || usage; GITDIR=$2; shift 2 ;;
    --image) [ $# -ge 2 ] || usage; IMAGE=$2; shift 2 ;;
    --auto) AUTO=1; shift ;;
    --as-host-user) AS_HOST_USER=1; shift ;;
    --rounds) [ $# -ge 2 ] || usage; ROUNDS=$2; shift 2 ;;
    --timeout) [ $# -ge 2 ] || usage; TIMEOUT=$2; shift 2 ;;
    *) usage ;;
  esac
done

if [ -z "$DIR" ]; then
  ICLOUD="$HOME/Library/Mobile Documents/iCloud~md~obsidian/Documents"
  [ -d "$ICLOUD" ] || { echo "Dossier iCloud d'Obsidian introuvable : $ICLOUD (préciser --dir)" >&2; exit 2; }
  DIR="$ICLOUD/Kura-TFS"
  mkdir -p "$DIR"
fi
[ -d "$DIR" ] || { echo "dossier introuvable : $DIR" >&2; exit 2; }
DIR=$(cd "$DIR" && pwd)

# Garde-fou : un dossier qui ressemble à un vrai vault (beaucoup de notes) est refusé.
# « || true » : head ferme le tube après 51 lignes, find reçoit SIGPIPE (code 141 avec pipefail).
N=$({ find "$DIR" -name '*.md' -not -path '*/kura-selftest/*' 2>/dev/null || true; } | head -n 51 | wc -l | tr -d ' ')
if [ "$N" -gt 50 ]; then
  echo "REFUS : $DIR contient plus de 50 notes — utiliser un dossier de TEST, jamais le vrai vault." >&2
  exit 2
fi

BASE="$DIR/kura-selftest"
CTL="$BASE/ctl"

now() { perl -MTime::HiRes=time -e 'printf "%.3f", time'; }
put() { printf '%s' "$2" > "$CTL/.$1.tmp"; mv "$CTL/.$1.tmp" "$CTL/$1"; }
sha() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }
container_alive() { [ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null || echo false)" = "true" ]; }
wait_for() {
  local f="$CTL/$1" waited=0
  while [ ! -f "$f" ]; do
    sleep 0.05; waited=$((waited + 1))
    if [ $waited -gt $((TIMEOUT * 20)) ]; then echo "délai dépassé en attendant $1" >&2; exit 1; fi
    # Mode complet : si le conteneur s'arrête avant d'avoir répondu, inutile d'attendre.
    if [ $HOST_ONLY -eq 0 ] && [ $((waited % 40)) -eq 0 ] && ! container_alive && [ ! -f "$f" ]; then
      echo "Le conteneur de test s'est arrêté. Ses messages :" >&2
      docker logs "$NAME" >&2 2>&1 || true
      exit 1
    fi
  done
}
# Dernier commit du dépôt de test, lu dans les fichiers (aucun git requis sur le Mac).
git_head() {
  local ref
  ref=$(sed -n 's/^ref: //p' "$GITDIR/HEAD" 2>/dev/null || true)
  if [ -n "$ref" ] && [ -f "$GITDIR/$ref" ]; then cat "$GITDIR/$ref"; else echo absent; fi
}

cleanup() {
  if [ $HOST_ONLY -eq 0 ]; then docker rm -f "$NAME" >/dev/null 2>&1 || true; fi
  if [ -n "$TMPGIT" ]; then rm -rf "$TMPGIT"; fi
}
trap cleanup EXIT

# ---- Préparation -------------------------------------------------------------------------------
mkdir -p "$CTL"
# Nouvelle session : le marqueur n'est recréé qu'une fois tout prêt (le conteneur l'attend).
rm -f "$BASE/.marker" "$CTL"/* "$BASE/from-container.md"
printf '# Note de test T-FS\n' > "$BASE/note.md"
printf '# Note de test T-FS\n\nTape une ligne ci-dessous, puis attends 2 secondes.\n\n' > "$BASE/obsidian.md"

if [ $HOST_ONLY -eq 1 ]; then
  if [ -n "$GITDIR" ]; then
    if [ ! -d "$GITDIR" ] || [ -z "$(ls -A "$GITDIR" 2>/dev/null)" ]; then
      git init --quiet --bare "$GITDIR"
      git --git-dir="$GITDIR" config kura.selftest true
    elif [ "$(git --git-dir="$GITDIR" config --get kura.selftest || true)" != "true" ]; then
      echo "REFUS : $GITDIR n'est pas un dépôt de test créé par ce script." >&2
      exit 2
    fi
  fi
  touch "$BASE/.marker"
  echo "Prêt. Lancer le conteneur : kura selftest fs --dir <montage du dossier>."
else
  command -v docker >/dev/null || { echo "docker introuvable : lancer ce script sur le Mac mini, dans le Terminal." >&2; exit 2; }
  if [ -z "$IMAGE" ]; then
    IMAGE=$(docker inspect -f '{{.Config.Image}}' kura-mcp 2>/dev/null || echo morphe777/kura:latest)
  fi
  USEROPT=""
  if [ $AS_HOST_USER -eq 1 ]; then USEROPT="$(id -u):$(id -g)"; fi
  echo "Test T-FS — dossier : $DIR"
  echo "Image : $IMAGE"
  docker rm -f "$NAME" >/dev/null 2>&1 || true   # conteneur d'un essai précédent (ou ancienne stack kura-tfs)
  # Dépôt git de test, temporaire, créé par le conteneur lui-même.
  TMPGIT=$(mktemp -d "$HOME/.kura-tfs.XXXXXX")
  GITDIR=$TMPGIT
  docker run --rm --entrypoint sh ${USEROPT:+--user} ${USEROPT:+"$USEROPT"} \
    --mount "type=bind,source=$GITDIR,target=/tfsgit" "$IMAGE" \
    -c 'git init --quiet --bare /tfsgit && git --git-dir=/tfsgit config kura.selftest true' >/dev/null
  touch "$BASE/.marker"
  docker run -d --name "$NAME" --read-only --tmpfs /tmp --cap-drop ALL \
    --security-opt no-new-privileges:true ${USEROPT:+--user} ${USEROPT:+"$USEROPT"} \
    --mount "type=bind,source=$DIR,target=/selftest" \
    --mount "type=bind,source=$GITDIR,target=/tfsgit" \
    "$IMAGE" kura selftest fs --dir /selftest --git-dir /tfsgit \
    --rounds "$ROUNDS" --timeout "$TIMEOUT" --wait 120 >/dev/null
  echo "Conteneur de test lancé."
fi

# ---- 1. modifications en place ---------------------------------------------------------------------
i=1
while [ $i -le "$ROUNDS" ]; do
  wait_for "ready$i"
  printf 'x' >> "$BASE/note.md"
  put "r$i" "$(wc -c < "$BASE/note.md" | tr -d ' ')"
  i=$((i + 1))
done
echo "Étape 1/4 : $ROUNDS modifications faites côté Mac."

# ---- 2. édition dans Obsidian --------------------------------------------------------------------
wait_for s2-ready
if [ $AUTO -eq 1 ]; then
  printf '\nÉdition simulée.\n' >> "$BASE/obsidian.md"
  put s2-saved "$(now)"
else
  echo
  echo ">>> À TOI (étape 2/4), dans Obsidian sur ce Mac :"
  echo "    1. Ouvre le coffre « Kura-TFS »."
  echo "       Première fois : sélecteur de coffres › ouvrir un dossier comme coffre ›"
  echo "       iCloud Drive › Obsidian › Kura-TFS."
  echo "    2. Ouvre la note kura-selftest › obsidian, tape une ligne, attends 2 secondes."
  echo "    Le test reprend tout seul."
  if [ "$(uname)" = Darwin ]; then open -a Obsidian >/dev/null 2>&1 || true; fi
fi

# ---- 3. fichier écrit par le conteneur -----------------------------------------------------------
wait_for s3
[ $AUTO -eq 1 ] || echo "Édition vue par le conteneur. Étape 3/4…"
F="$BASE/from-container.md"
if [ ! -f "$F" ]; then put s3-host "fichier absent côté hôte"
elif [ "$(sha "$F")" != "$(cat "$CTL/s3")" ]; then put s3-host "contenu différent côté hôte"
elif [ ! -r "$F" ] || [ ! -w "$F" ]; then put s3-host "fichier non lisible/inscriptible par l'utilisateur hôte ($(ls -l "$F"))"
else
  printf '\nRééditée par l hôte.\n' >> "$F"
  put s3-host ok
fi

# ---- 4. git ------------------------------------------------------------------------------------------
if [ -n "$GITDIR" ]; then
  wait_for s4
  echo "Étape 4/4 : commit git…"
  put s4-host "$(git_head)"
fi

wait_for done
RES=$(cat "$CTL/done")

if [ $HOST_ONLY -eq 1 ]; then
  echo "Résultat conteneur : $RES"
  [ "$RES" = "OK" ]
  exit
fi

docker wait "$NAME" >/dev/null 2>&1 || true
echo
echo "Détail :"
docker logs "$NAME" 2>&1 | grep -E '^\[|^T-FS' || true
echo
if [ "$RES" = "OK" ]; then
  echo "=========================================="
  echo "  T-FS : OK"
  echo "=========================================="
  echo "Facultatif : ouvre kura-selftest › from-container dans Obsidian, elle doit s'afficher normalement."
  echo "Le coffre Kura-TFS peut ensuite être supprimé (dans Obsidian, puis dans le Finder)."
else
  echo "=========================================="
  echo "  T-FS : ÉCHEC"
  echo "=========================================="
  echo "Ne crée aucun jeton en écriture. Copie tout ce qui est affiché ci-dessus et envoie-le."
fi
[ "$RES" = "OK" ]

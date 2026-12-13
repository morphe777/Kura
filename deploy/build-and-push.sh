#!/bin/bash
# Construit l'image Kura pour le Mac mini (linux/arm64) et la pousse sur Docker Hub (morphe777/kura),
# avec le tag de version et « latest ». Même principe que Mémento (install/build-and-push.sh) :
# uniquement depuis un commit propre portant le tag vVERSION, pour que chaque image corresponde à un commit.
#
#   deploy/build-and-push.sh            # build arm64 + vérifs + push
#   deploy/build-and-push.sh --no-push  # build + vérifs seulement
#
# Pré-requis sur une machine x86_64 : émulation arm64 (qemu) enregistrée dans binfmt_misc, par ex.
#   sudo apt-get install -y qemu-user-static
set -euo pipefail

DOCKER_USERNAME="morphe777"
REPO_NAME="kura"
PLATFORM="linux/arm64"
# Manifeste linux/arm64 (v8) de l'index python:3.12-slim épinglé dans deploy/Dockerfile
# (sha256:5b5fe805…6016). Le builder « legacy » réutiliserait sinon une variante amd64 déjà présente en local.
PYTHON_IMAGE_ARM64="python:3.12-slim@sha256:d85015f061f0c189e6cc615135bf107d344b9eedcfaaf9d13c45aca0377c6a35"
# Étape Node (front, E77) : manifeste linux/arm64 de l'index node:24-bookworm-slim épinglé dans deploy/Dockerfile
# (sha256:115c0283…27b8). Le builder legacy exige la même plateforme pour toutes les étapes (émulée, plus lent).
NODE_IMAGE_ARM64="node:24-bookworm-slim@sha256:e373d4d34685f44f7e8882ac378dc02e897f0592653dfd0ae70f7a3a6eaf5ef6"
BUILD_DATE=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
cd "$(dirname "$0")/.."

VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/kura/__init__.py)
IMAGE="$DOCKER_USERNAME/$REPO_NAME"
echo "🐳 Build & Push Kura v${VERSION} ($PLATFORM)"
echo "======================================="
echo "Image : $IMAGE:$VERSION"
echo ""

if ! docker info &> /dev/null; then
    echo "❌ Docker non accessible"; exit 1
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "❌ Modifications non commitées : commiter d'abord"; exit 1
fi
if [ "$(git describe --exact-match --tags HEAD 2>/dev/null)" != "v$VERSION" ]; then
    echo "❌ Le commit courant n'a pas le tag v$VERSION (git tag v$VERSION, après make test)"; exit 1
fi
if [ "$(uname -m)" != "aarch64" ] && [ "$(uname -m)" != "arm64" ] && [ ! -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ]; then
    echo "❌ Pas d'émulation arm64 (qemu-aarch64 absent de binfmt_misc) : sudo apt-get install -y qemu-user-static"
    exit 1
fi

COMMIT=$(git rev-parse --short HEAD)

echo "🔨 Build de l'image ($PLATFORM, émulée : plusieurs minutes)..."
docker build \
    --platform "$PLATFORM" \
    --build-arg PYTHON_IMAGE="$PYTHON_IMAGE_ARM64" \
    --build-arg NODE_IMAGE="$NODE_IMAGE_ARM64" \
    --build-arg VERSION="$VERSION" \
    --build-arg BUILD_DATE="$BUILD_DATE" \
    --build-arg KURA_COMMIT="$COMMIT" \
    -f deploy/Dockerfile \
    -t "$IMAGE:$VERSION" \
    -t "$IMAGE:latest" \
    .

echo "🔎 Vérifications..."
ARCH=$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$IMAGE:$VERSION")
[ "$ARCH" = "$PLATFORM" ] || { echo "❌ Architecture inattendue : $ARCH"; exit 1; }
docker run --rm --platform "$PLATFORM" "$IMAGE:$VERSION" kura --version
docker run --rm --platform "$PLATFORM" --entrypoint git "$IMAGE:$VERSION" --version
docker run --rm --platform "$PLATFORM" --entrypoint python "$IMAGE:$VERSION" -c \
    "import kura.admin.spa as s; assert (s.web_dir() / 'index.html').is_file(); print('   front embarqué : OK')"
docker run --rm --platform "$PLATFORM" --entrypoint python "$IMAGE:$VERSION" -c \
    "import sys, kura.admin.core as c; v = c.build_commit(); print('   commit :', v); sys.exit(v != sys.argv[1])" "$COMMIT"
[ "$(docker run --rm --platform "$PLATFORM" --entrypoint id "$IMAGE:$VERSION" -u)" = "10001" ] || { echo "❌ uid"; exit 1; }
echo "   $ARCH, uid 10001 : OK"

if [ "${1:-}" = "--no-push" ]; then
    echo "✅ Image construite (sans push) : $IMAGE:$VERSION"; exit 0
fi

echo "🔑 Login Docker Hub..."
docker login

echo "📤 Push vers Docker Hub..."
docker push "$IMAGE:$VERSION"
docker push "$IMAGE:latest"

echo ""
echo "✅ Image disponible :"
echo "   $IMAGE:$VERSION"
echo "   $IMAGE:latest"

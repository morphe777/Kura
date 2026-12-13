# syntax=docker/dockerfile:1
# Kura — image du serveur MCP (docs/specs/06 « Dockerfile »).
# Construire depuis la racine du dépôt :  docker build -f deploy/Dockerfile -t kura:0.1.0 .
# Base épinglée par digest (index multi-arch : arm64 pour le Mac mini M1, amd64 pour la CI).
ARG PYTHON_IMAGE=python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
# Front d'administration (E77) : construit avec Node, seule sa sortie (HTML/JS/CSS) entre dans l'image.
# build-and-push.sh passe le manifeste arm64 (le builder legacy exige une seule plateforme).
ARG NODE_IMAGE=node:24-bookworm-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8

FROM ${NODE_IMAGE} AS web
RUN npm install -g pnpm@12.15.0
WORKDIR /web
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY web/ ./
# Fenêtre « Nouveautés » (E78) : le CHANGELOG est embarqué dans le front (lu en ../CHANGELOG.md).
COPY CHANGELOG.md /CHANGELOG.md
# Commit court affiché dans le pied de page (E78) : pas de .git dans le contexte, il vient du build-arg.
ARG KURA_COMMIT=dev
# vite écrit dans ../src/kura/admin/web (cf. web/vite.config.ts), build.json compris
RUN mkdir -p /src/kura/admin && KURA_COMMIT="$KURA_COMMIT" pnpm build \
 && test -f /src/kura/admin/web/index.html && test -f /src/kura/admin/web/build.json

FROM ${PYTHON_IMAGE} AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 \
    UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
RUN pip install uv==0.13.7
WORKDIR /src
# Dépendances d'abord (cache de couche), puis le projet, non éditable.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY --from=web /src/kura/admin/web ./src/kura/admin/web
RUN uv sync --frozen --no-dev --no-editable \
 && test -f "$(/app/.venv/bin/python -c 'import kura.admin, pathlib; print(pathlib.Path(kura.admin.__file__).parent)')/web/index.html"

FROM ${PYTHON_IMAGE} AS runtime
ARG VERSION=dev
ARG BUILD_DATE=unknown
LABEL org.opencontainers.image.title="kura" \
      org.opencontainers.image.description="Kura — passerelle MCP sécurisée vers un vault Obsidian" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/morphe777/Kura" \
      org.opencontainers.image.created="${BUILD_DATE}"
# Paquets runtime : git, tini, ca-certificates, tzdata (fuseaux horaires, cf. E47). Rien d'autre.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git tini ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/* \
 # Limité au conteneur : les fichiers montés de l'hôte n'appartiennent pas à l'uid 10001.
 && git config --system safe.directory '*' \
 && groupadd --system --gid 10001 kura \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /data --shell /usr/sbin/nologin kura \
 # /data appartient à 10001 : le volume nommé kura-data hérite de ces droits au premier montage.
 && mkdir -p /data /vault /git /config /backups /sources /git-sources /mnt/sources \
 && chown 10001:10001 /data /backups \
 && chmod 0700 /data
COPY --from=build /app/.venv /app/.venv
# Script du test T-FS, à lancer sur l'hôte : bash <(docker run --rm --entrypoint cat <image> /app/tfs.sh)
COPY tests/tfs/tfs.sh /app/tfs.sh
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KURA_CONFIG=/config/config.toml
USER 10001:10001
WORKDIR /data
EXPOSE 8443 8444
# Appel local uniquement ; certificat ignoré pour ce seul appel (127.0.0.1 n'est pas forcément dans le SAN).
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import ssl,urllib.request as u;c=ssl.create_default_context();c.check_hostname=False;c.verify_mode=ssl.CERT_NONE;u.urlopen('https://127.0.0.1:8443/healthz',context=c,timeout=4).read()"]
ENTRYPOINT ["tini", "--"]
CMD ["kura", "serve"]

# Installer Kura sur le Mac mini (Docker Desktop + Portainer)

Référence : `docs/specs/06-deploiement-exploitation.md`. Les étapes sont dans l'ordre ; **l'étape 4 (T-FS) est bloquante**.

Fichiers de ce dossier :

| Fichier | Rôle |
|---|---|
| `Dockerfile` | Image `kura` (python:3.12-slim épinglée par digest, uid 10001, git + tini + ca-certificates) |
| `build-and-push.sh` | Build arm64 et push sur Docker Hub (`morphe777/kura`), depuis un commit tagué |
| `compose.yaml` | Stack Portainer `kura` (conteneur `kura-mcp`, image `morphe777/kura`) |
| `stack.env.example` | Variables de la stack : des **chemins**, jamais de secrets |
| `config.example.toml` | Modèle de `config.toml` (monté en lecture seule sur `/config`) |
| `pf.kura.conf.example` | Règles `pf` d'exemple |
| `native/` | Repli natif launchd (seulement si le T-FS échoue partout) |

## 1. Pré-requis sur le Mac mini

1. Docker Desktop : activer « Start Docker Desktop when you sign in ». Dans *Settings → Resources → File sharing*, ne garder que les dossiers nécessaires : le vault, le git-dir (`~/.kb-history.git`), `~/kura`.
2. Choisir le mode de redémarrage (cf. spec 06 « R1 »). Recommandé : **FileVault activé** avec ouverture de session manuelle, plus un onduleur. Dans tous les cas :
   ```sh
   sudo pmset -a autorestart 1
   sudo pmset -a sleep 0
   ```
3. Créer les dossiers, hors iCloud :
   ```sh
   mkdir -p ~/kura/config/tls ~/kura/backups && chmod 700 ~/kura ~/kura/config ~/kura/backups
   ```

## 2. TLS et reverse proxy

Kura parle **toujours** HTTPS : jetons et notes ne circulent jamais en clair sur le LAN (menace T9). Deux montages :

**A. Derrière un reverse proxy HTTPS (ex. Nginx Proxy Manager) — recommandé**

```
agent ──HTTPS (certificat public du RP)──▶ RP ──HTTPS (certificat PKI)──▶ Kura 198.51.100.8:8443
```

1. Certificat **pour le tronçon RP → Kura**, émis par ta PKI. Son SAN couvre l'adresse que le RP utilise pour joindre Kura (ex. `198.51.100.8`, ou un nom interne). Le nom public n'a pas besoin d'y figurer.
   - `config/tls/server.pem` : le certificat **suivi de la chaîne intermédiaire** ;
   - `config/tls/server-key.pem` : la clé privée PEM, **sans phrase de passe**.
2. `config.toml`, section `[server]` :
   - `public_hostnames = ["kura.mondomaine.tld", "198.51.100.8"]` : le nom public **et** l'adresse interne ;
   - `public_port = 443`.
3. Proxy host dans le RP :
   - domaine `kura.mondomaine.tld` ;
   - schéma **`https`**, hôte `198.51.100.8`, port `8443` ;
   - certificat SSL du RP et *Force SSL* activés ;
   - websockets inutiles ;
   - pas de cache.
4. Optionnel, pour que le RP **vérifie** le certificat de Kura (avec NPM, onglet *Advanced*) :
   ```nginx
   proxy_ssl_verify on;
   proxy_ssl_trusted_certificate /data/custom_ssl/ma-ca.pem;   # certificat de la CA de ta PKI
   proxy_ssl_name 198.51.100.8;                                # nom présent dans le SAN
   ```
5. Pare-feu `pf` : le port 8443 du Mac mini n'est autorisé **que depuis l'IP du RP**.
6. URL donnée aux agents : `https://kura.mondomaine.tld/mcp`. Admin : `https://kura.mondomaine.tld/admin/`.

**B. Sans reverse proxy** : un certificat de ta PKI (ou mkcert), dont le SAN contient les `public_hostnames` (ex. `kura.lan`, `198.51.100.8`). La CA doit être installée sur chaque client : trust store Linux, et `NODE_EXTRA_CA_CERTS` pour Claude Code.

## 3. Configuration

```sh
cp deploy/config.example.toml ~/kura/config/config.toml && chmod 600 ~/kura/config/config.toml
```

Éditer au minimum :
- `public_hostnames`, et les CIDR de vos VLAN ;
- `[backup] age_recipients` : clé **publique** `age1…`. Générer la paire **hors du Mac mini** avec `age-keygen -o kura-backup.key` et garder la clé privée dans le gestionnaire de mots de passe. Sans destinataire, aucune sauvegarde n'est écrite et une alerte `backup_failure` est levée.

La config ne contient **aucun secret**. Le mot de passe admin, le TOTP et les jetons vivent dans la base (volume `kura-data`).

## 4. Test T-FS — BLOQUANT

À faire **avant toute mise en service**. Le pas à pas est dans **`tests/tfs/README.md`** : un coffre Obsidian de test dans iCloud, le script `tfs-host.sh` dans le Terminal du Mac, la stack Portainer `kura-tfs` (`tests/tfs/compose.yaml`).

Le test vérifie :
- qu'une modif en place est visible **immédiatement** (20 tours) ;
- qu'une édition Obsidian est visible en < 2 s ;
- qu'une écriture atomique du conteneur est relue et rééditable par le Mac ;
- qu'un commit fait par le conteneur est visible côté hôte ;
- que le rescan prend < 10 s.

**Échec du point 1 ou 2 → pas de mise en service** : essayer OrbStack, puis le repli natif (`deploy/native/`).

## 5. Image (Docker Hub)

L'image arm64 est publiée sur Docker Hub, dans le dépôt public **`morphe777/kura`**, par `deploy/build-and-push.sh`. Ce script s'exécute depuis la machine de développement, sur un commit propre tagué `vX.Y.Z`. Le Mac mini ne construit rien : Portainer tire l'image.

## 6. Stack Portainer

1. *Stacks → Add stack*, nom `kura`. Source : le dépôt Git qui héberge `compose.yaml` (ou le *Web editor*). L'image y est épinglée : `morphe777/kura:X.Y.Z`.
2. *Environment variables* : reprendre `deploy/stack.env.example`.
   - Ce sont des chemins, pas des secrets.
   - `KURA_VAULT_PATH` contient des espaces : la valeur se saisit telle quelle, sans guillemets.
   - Un chemin manquant fait échouer le déploiement.
3. *Deploy the stack*.
4. Mot de passe admin (≥ 14 caractères) : Portainer › *Containers › kura-mcp › Console*, *Command* `/bin/sh`, puis :
   ```sh
   kura admin set-password
   kura check
   ```
   `kura check` doit finir sur `OK`. Depuis un terminal sur le Mac, c'est l'équivalent de `docker exec -it kura-mcp kura admin set-password`.
5. Ouvrir `https://kura.lan:8443/admin/`, se connecter, puis **activer le TOTP** (*Paramètres*).
6. **Mise à jour** : changer la version de l'image dans `compose.yaml` (dépôt Git), puis *Pull and redeploy*.

Ne **pas** créer l'auto-commit launchd prévu sur l'hôte : Kura est le seul écrivain git et fait lui-même le commit horaire.

## 7. Pare-feu `pf`

Adapter `deploy/pf.kura.conf.example` : 8443 depuis les sous-réseaux homelab seulement, 9001 (agent Portainer) depuis le serveur Portainer seulement.

`trust_source_ip` reste `false` : avec Docker Desktop, l'IP vue par le conteneur n'est pas fiable. La barrière IP, c'est `pf`, et l'admin affiche ce mode.

## 8. Jetons et clients

1. *Jetons → Nouveau jeton* : une paire agent + LLM par jeton, avec les sensibilités et dossiers minimaux. Le jeton s'affiche **une seule fois**, avec les extraits `claude mcp add` et `.mcp.json`.
2. Vérifier l'**Aperçu de visibilité** de chaque jeton.
3. Tester depuis chaque agent avec l'outil `whoami`, puis `search_notes`.

## 9. Couper les anciens accès

Démonter `/mnt/kb` sur ava-gui et **retirer l'accès SMB de `agents-share`**. Sans cela, Kura est contournable (T10).

## Exploitation

| Besoin | Commande |
|---|---|
| Révoquer un jeton sans l'UI | `docker exec kura-mcp kura token revoke <nom>` (aussi `list`, `suspend`, `reactivate`) |
| Réinitialiser le TOTP | `docker exec -it kura-mcp kura admin reset-totp` |
| Lever un verrouillage de connexion admin | `docker exec kura-mcp kura admin unlock` |
| Reconstruire l'index | `docker exec kura-mcp kura index rebuild` |
| Vérifier l'installation | `docker exec kura-mcp kura check` |
| Sauvegarde immédiate | `docker exec kura-mcp kura backup` (planifiée chaque jour à `[backup] time`, heure UTC du conteneur) |
| Restaurer | Sur une machine qui a la clé privée age : `kura restore ~/kura/backups/AAAA-MM-JJ /dossier/vide --identity kura-backup.key`. Cela crée `data/`, `git/` (clone du bundle) et `config/`. Recréer ensuite le volume `kura-data` à partir de `data/kura.db`, puis lancer `kura check`. |
| Logs | `docker logs kura-mcp` (JSON, sans contenu de note ni jeton). L'audit est en base, visible dans l'écran *Audit*. |

**Mise à jour :**
1. Construire `kura:x.y.z`, mettre à jour `KURA_VERSION` dans la stack, puis *Update the stack*.
2. Les migrations SQLite s'appliquent au démarrage, avec une sauvegarde automatique de la base juste avant.
3. Retour arrière : image précédente, plus restauration de la base si une migration a eu lieu.

**Copie hors machine :** elle est **tirée** par le homelab (rsync/SSH depuis PBS, ou Time Machine vers le NAS). Rien ne part vers internet. iCloud n'est pas une sauvegarde.

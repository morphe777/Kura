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
   mkdir -p ~/kura/config ~/kura/backups && chmod 700 ~/kura ~/kura/backups && chmod 755 ~/kura/config
   ```

## 2. Ports, TLS et reverse proxy

Kura ouvre **deux portes séparées**, toutes deux en HTTPS :

| Port | Sert | Publication par défaut (compose) |
|---|---|---|
| **8443** | `/mcp` (agents) et `/healthz` | `KURA_BIND_IP` (obligatoire, ex. IP LAN du Mac mini) |
| **8444** | `/admin` et `/healthz` | `KURA_ADMIN_BIND_IP` (obligatoire : `127.0.0.1` = Mac mini seulement, IP LAN si RP) |

`/admin` n'existe pas sur 8443 et `/mcp` n'existe pas sur 8444 (404). Le filtrage se fait donc **par port** (Docker, `pf`, RP), pas par chemin.

**Certificat : rien à faire.** Sans `tls_cert`/`tls_key` dans la config, Kura génère un certificat **auto-signé** dans le volume `kura-data` (`/data/tls`) :
- valable 1 an ;
- vérifié chaque jour, régénéré automatiquement 30 jours avant expiration, ou si `public_hostnames` change ;
- rechargé **sans redémarrage**.

Les jetons et les notes ne circulent jamais en clair sur le LAN (menace T9).

**Derrière un reverse proxy (ex. Nginx Proxy Manager)**

```
agents ──HTTPS (cert du RP)──▶ RP ──HTTPS (auto-signé)──▶ 198.51.100.8:8443  (MCP)
admin  ──HTTPS (cert du RP)──▶ RP ──HTTPS (auto-signé)──▶ 198.51.100.8:8444  (admin, + liste d'accès du RP)
```

1. `config.toml`, section `[server]` :
   - `public_hostnames = ["kura.mondomaine.tld", "198.51.100.8"]` et `public_port = 443` ;
   - `admin_hostnames = ["kura-admin.mondomaine.tld", "198.51.100.8", "127.0.0.1", "localhost"]` et `admin_public_port = 443`.
2. Variables de la stack : `KURA_ADMIN_BIND_IP=198.51.100.8`, pour que le RP atteigne 8444.
3. Deux *proxy hosts* dans le RP, chacun en schéma **`https`**, avec le certificat du RP, *Force SSL*, sans cache ni websockets :
   - `kura.mondomaine.tld` → `198.51.100.8:8443` ;
   - `kura-admin.mondomaine.tld` → `198.51.100.8:8444`, avec une **liste d'accès** (IP d'administration et/ou authentification du RP).
   - sur le proxy host de l'admin seulement, onglet *Advanced* › *Custom Nginx Configuration*, pour que l'adresse sans `/admin/` mène à l'interface (Kura répond 404 sur `/`) :
     ```nginx
     location = / {
         return 302 /admin/;
     }
     ```
     Jamais sur le proxy host MCP : les agents appellent `/mcp`. Vérifier : `curl -skI https://kura-admin.mondomaine.tld/ | grep -i '^location'` → `location: /admin/`.
4. Le RP ne vérifie pas le certificat de Kura : c'est le comportement par défaut de NPM, et c'est requis avec un auto-signé.
5. `pf` : 8443 et 8444 autorisés **seulement depuis l'IP du RP** (voir §7).
6. URL des agents : `https://kura.mondomaine.tld/mcp`. Admin : `https://kura-admin.mondomaine.tld/admin/`.

**Sans reverse proxy** : agents sur `https://198.51.100.8:8443/mcp`, admin sur `https://127.0.0.1:8444/admin/` depuis le Mac mini. Chaque client doit alors faire confiance au certificat auto-signé de Kura (`docker exec kura-mcp cat /data/tls/server.pem`). À éviter : il change à chaque renouvellement.

**Certificat de votre PKI (optionnel)** : le déposer dans `~/kura/config/tls/` (`server.pem` = certificat + chaîne ; `server-key.pem` = clé sans phrase de passe), puis décommenter `tls_cert`/`tls_key`. Un certificat remplacé sur disque est rechargé automatiquement dans les 24 h.

## 3. Configuration

```sh
cp deploy/config.example.toml ~/kura/config/config.toml && chmod 600 ~/kura/config/config.toml
```

Éditer au minimum :
- `public_hostnames` (et `admin_hostnames`/`*_public_port` derrière un RP, cf. §2), et les CIDR de vos VLAN ;
- `[backup] age_recipients` : clé **publique** `age1…`. Générer la paire **hors du Mac mini** avec `age-keygen -o kura-backup.key` et garder la clé privée dans le gestionnaire de mots de passe. Sans destinataire, aucune sauvegarde n'est écrite et une alerte `backup_failure` est levée.

La config ne contient **aucun secret**. Le mot de passe admin, le TOTP et les jetons vivent dans la base (volume `kura-data`).

### Sources annexes (optionnel)

En plus du vault, Kura peut servir d'autres dossiers du Mac (« sources »).

**Depuis l'admin (lecture seule, le plus simple, E75).** La stack monte une fois pour toutes un dossier parent (`KURA_SOURCES_DIR`) en lecture seule sur `/mnt/sources`. Pour ajouter une source :

1. ranger (ou créer) le dossier à servir **dans** `KURA_SOURCES_DIR` ; Docker Desktop doit partager ce dossier (*Settings → Resources → File sharing*) ;
2. admin › Administration › Réglages › Sources › *Ajouter une source* : choisir le sous-dossier, un nom, une catégorie par défaut, puis **Enregistrer** ;
3. redémarrer le conteneur (Portainer › *Restart*) ; la source passe à « servie » ;
4. cocher la source dans les jetons concernés (admin › Jetons) : **une source non cochée est invisible**.

**Depuis `config.toml` (nécessaire pour une source en écriture).** Pour chacune :

1. déclarer un bloc `[[sources]]` dans `config.toml` (modèle commenté à la fin de `config.example.toml`) ;
2. ajouter le montage dans la stack (bloc commenté dans `compose.yaml`) : `target: /sources/<nom>`, avec `read_only: true` pour une source en lecture seule ;
3. pour une source **en écriture** : créer son dépôt git dédié (même procédure que `KURA_GIT_DIR`, §1) et le monter sur le `git_dir` déclaré (ex. `/git-sources/lab`) ;
4. redémarrer la stack, lancer `docker exec -it kura-mcp kura check` (ligne `source <nom>`), puis cocher la source dans les jetons concernés (admin › Jetons) : **une source non cochée est invisible**.

Les agents l'adressent `nom:chemin` (ex. `docs:guides/install.md`) ; `whoami` liste leurs sources. Une note sans `sensitivity` reste invisible, sauf `default_sensitivity` sur une source en lecture seule.

## 4. Test T-FS — BLOQUANT

À faire **avant tout jeton en écriture**, sur le **Mac mini**, dans l'app **Terminal**, en une commande :

```sh
bash <(docker run --rm --entrypoint cat morphe777/kura:0.7.0 /app/tfs.sh)
```

Une seule action manuelle (taper une ligne dans Obsidian), résultat OK / ÉCHEC en ~3 minutes. Détail : **`tests/tfs/README.md`**.

**Échec aux étapes 1 ou 2 → pas de mise en service** : essayer OrbStack, puis le repli natif (`deploy/native/`).

## 5. Image (Docker Hub)

L'image arm64 est publiée sur Docker Hub, dans le dépôt public **`morphe777/kura`**, par `deploy/build-and-push.sh`. Ce script s'exécute depuis la machine de développement, sur un commit propre tagué `vX.Y.Z`. Le Mac mini ne construit rien : Portainer tire l'image.

## 6. Stack Portainer

1. *Stacks → Add stack*, nom `kura`. Source : le dépôt Git qui héberge `compose.yaml` (ou le *Web editor*). L'image y est épinglée : `morphe777/kura:X.Y.Z`.
2. *Environment variables* : reprendre `deploy/stack.env.example`.
   - Ce sont des chemins, pas des secrets.
   - `KURA_VAULT_PATH` contient des espaces : la valeur se saisit telle quelle, sans guillemets.
   - Toutes les variables doivent être renseignées.
3. *Deploy the stack*.
4. Mot de passe admin (≥ 14 caractères) : Portainer › *Containers › kura-mcp › Console*, *Command* `/bin/sh`, puis :
   ```sh
   kura admin set-password
   kura check
   ```
   `kura check` doit finir sur `OK`. Depuis un terminal sur le Mac, c'est l'équivalent de `docker exec -it kura-mcp kura admin set-password`.
5. Ouvrir l'admin, **port 8444** : `https://kura-admin.mondomaine.tld/admin/` derrière le RP, ou `https://127.0.0.1:8444/admin/` depuis le Mac mini. Se connecter, puis **activer le TOTP** (*Paramètres*).
6. **Mise à jour** : changer la version de l'image dans `compose.yaml` (dépôt Git), puis *Pull and redeploy*.

Ne **pas** créer l'auto-commit launchd prévu sur l'hôte : Kura est le seul écrivain git et fait lui-même le commit horaire.

## 7. Pare-feu `pf`

Adapter `deploy/pf.kura.conf.example` : 8443 (MCP) et 8444 (admin) depuis l'IP du reverse proxy seulement (ou 8443 depuis les sous-réseaux homelab sans RP), 9001 (agent Portainer) depuis le serveur Portainer seulement.

`trust_source_ip` reste `false` : avec Docker Desktop, l'IP vue par le conteneur n'est pas fiable. La barrière IP, c'est `pf`, et l'admin affiche ce mode.

## 8. Jetons et clients

0. *Rôles → Nouveau rôle* : cocher les droits par catégorie (Lecture, Écriture du corps, Métadonnées du front matter, Création, Déplacement, Suppression) et les capacités. Rôle **Classifier** (0.6) : cocher **seulement** la capacité Classement, aucun droit ; elle donne la lecture de toutes les catégories et de « Non classée », et le jeton du classifier ne porte que ce rôle.
1. *Jetons → Nouveau jeton* : une paire agent + LLM par jeton, avec les rôles et dossiers minimaux. Le jeton s'affiche **une seule fois**, avec les extraits `claude mcp add` et `.mcp.json`.
2. Vérifier l'**Aperçu de visibilité** de chaque jeton.
3. Tester depuis chaque agent avec l'outil `whoami`, puis `search_notes`.

4. Processus externes (sans MCP) : même jeton sur l'**API REST** `https://kura-mcp.example.test/api/v1/tools` (voir `docs/API.md`).
5. *Catégories* : la liste des catégories (`kura_category` dans les notes) se gère dans l'admin ; la description (10 000 caractères) est la définition lue par le classifier. *Arborescence* : donner une catégorie aux dossiers de 1er niveau pour que les agents sachent où écrire (`list_folders`).

### Notifications Telegram (optionnel)

Seul appel sortant de Kura, désactivé par défaut. Le conteneur doit pouvoir joindre `api.telegram.org:443`.

1. Dans Telegram, écrire à **@BotFather** → `/newbot` → noter le jeton du bot (`123456789:ABC…`).
2. Écrire un message à votre bot, puis ouvrir `https://api.telegram.org/bot<JETON>/getUpdates` dans un navigateur : noter `chat.id`.
3. Admin → *Administration* → *Notifications Telegram* : jeton, chat_id, cocher **Activer**, choisir jour et heure du rapport → *Enregistrer* → *Envoyer un test*.

Le jeton du bot reste en base (sauvegarde chiffrée) et n'est jamais réaffiché ; *Oublier le jeton* l'efface.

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

**Passage à 0.6 (front matter `kura_*`) :**
1. Après la mise à jour, les notes qui n'ont que l'ancien `sensitivity:` sont **non classées** (invisibles des agents, sauf du classifier) : rien ne fuit, mais rien n'est lisible avant la reprise.
2. *Administration → Gardien du front matter* : le compteur « note(s) à compléter » dit combien de notes Kura va reprendre.
3. **Après le T-FS**, cocher « Ajout automatique du front matter » : chaque minute, 50 notes inchangées depuis 5 min reçoivent `kura_id` et leurs anciennes clés passent en `kura_*` (`sensitivity` → `kura_category`…), un commit git par passage. Le compteur tombe à 0 en quelques minutes.
4. Laisser l'interrupteur activé : les nouvelles notes écrites dans Obsidian sont complétées de la même façon.

**Copie hors machine :** elle est **tirée** par le homelab (rsync/SSH depuis PBS, ou Time Machine vers le NAS). Rien ne part vers internet. iCloud n'est pas une sauvegarde.

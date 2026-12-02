# Test T-FS pas à pas (Mac mini, ~15 minutes)

**But.** Vérifier qu'un conteneur Docker Desktop voit **tout de suite** les modifications faites sur le Mac dans un dossier iCloud, et inversement. Si ce n'est pas le cas, Kura risque d'écraser une note avec une version périmée. On ne met donc rien en service avant que ce test soit **OK**.

On teste sur un **coffre Obsidian de test**, jamais sur le vrai vault « Perso ».

Deux acteurs travaillent ensemble :
- **le Mac** : le script `tfs-host.sh`, lancé dans le Terminal, joue l'humain (modifie des fichiers, relit ce que le conteneur écrit) ;
- **le conteneur** : la stack Portainer `kura-tfs` joue Kura.

Ils se parlent par de petits fichiers dans le dossier de test.

## 1. Préparer (une seule fois)

1. **Coffre de test** : dans Obsidian sur le Mac, *Ouvrir un autre coffre → Créer un coffre*. Nom `Kura-TFS`, case **« Stocker dans iCloud »** cochée. Il se trouve alors dans `~/Library/Mobile Documents/iCloud~md~obsidian/Documents/Kura-TFS` et apparaît aussi sur l'iPad.
2. **Script hôte** : récupérer `tests/tfs/tfs-host.sh` du dépôt Kura sur le Mac, par exemple dans `~/kura/`.
3. **Copie du vault** (pour mesurer le temps de rescan), hors iCloud. Dans le Terminal :
   ```sh
   mkdir -p ~/kura
   cp -R "$HOME/Library/Mobile Documents/iCloud~md~obsidian/Documents/Perso" ~/kura/vault-copy
   ```
   Si iCloud « optimise le stockage », vérifier que le vault est entièrement téléchargé sur le Mac avant de copier.
4. **Docker Desktop** › *Settings › Resources › File sharing* : `/Users` doit être dans la liste (c'est le cas par défaut).

## 2. Lancer le script sur le Mac (Terminal, fenêtre à garder ouverte)

```sh
bash ~/kura/tfs-host.sh "$HOME/Library/Mobile Documents/iCloud~md~obsidian/Documents/Kura-TFS" \
     --git-dir ~/kura/tfs-history.git
```

Le script crée `Kura-TFS/kura-selftest/` et le dépôt git de test, puis affiche « Prêt ». Il attend le conteneur pendant 30 minutes au plus.

## 3. Déployer la stack de test dans Portainer

1. *Stacks → Add stack*, nom **`kura-tfs`**.
2. Source : le dépôt Git qui héberge les compose, fichier `tests/tfs/compose.yaml`. Ou bien coller son contenu dans le *Web editor*.
3. *Environment variables* (remplacer `VOUS` par ton nom d'utilisateur macOS, chemins sans guillemets) :
   | Nom | Valeur |
   |---|---|
   | `KURA_TFS_DIR` | `/Users/VOUS/Library/Mobile Documents/iCloud~md~obsidian/Documents/Kura-TFS` |
   | `KURA_TFS_GIT_DIR` | `/Users/VOUS/kura/tfs-history.git` |
   | `KURA_TFS_VAULT_COPY` | `/Users/VOUS/kura/vault-copy` |
4. *Deploy the stack*.

## 4. Pendant le test

1. **Étape 1** : 20 modifications en place, automatiques, quelques secondes.
2. **Étape 2** : le Terminal affiche `>>> Étape 2`. Dans Obsidian (coffre `Kura-TFS`), ouvrir `kura-selftest/obsidian.md`, taper une ligne, puis attendre 2 secondes (Obsidian enregistre tout seul).
3. **Étapes 3 à 5** : automatiques.

Fin : le Terminal affiche `Résultat conteneur : OK` (ou `FAIL`). Le détail ligne par ligne est dans **Portainer › Containers › kura-tfs › Logs**, par exemple :

```
[OK  ] 1-modif-en-place : 20/20 modifications visibles immédiatement
[OK  ] 2-edition-obsidian : visible 180 ms après l'enregistrement
[OK  ] 3-ecriture-atomique : contenu exact relu par l'hôte, rééditable, …
[OK  ] 4-git : commit 1a2b3c4d5e visible côté hôte
[OK  ] 5-rescan : 412 notes indexées en 2.3 s (seuil 10 s)
T-FS : OK
```

## 5. Vérifications à la main (2 minutes)

- Dans Obsidian sur le Mac, ouvrir `kura-selftest/from-container.md` (écrit par le conteneur). Il doit s'afficher et se modifier normalement.
- Sur l'**iPad**, coffre `Kura-TFS` : `from-container.md` doit apparaître après la synchronisation iCloud, avec la ligne ajoutée par le Mac.

## 6. Conclure

- **Tout OK** → supprimer la stack `kura-tfs` dans Portainer, puis passer à l'installation (`deploy/README.md`). Le coffre de test, `~/kura/tfs-history.git` et `~/kura/vault-copy` peuvent être supprimés.
- **FAIL à l'étape 1 ou 2** → **pas de mise en service**. Garder les logs : prochaine piste, OrbStack, puis le repli natif.
- **FAIL à l'étape 3, 4 ou 5** → envoyer les logs. C'est en général une question de droits ou de chemin, corrigeable.
- Pour **relancer** : relancer le script (étape 2), puis *Update the stack* dans Portainer (ou *Start* sur le conteneur `kura-tfs`).

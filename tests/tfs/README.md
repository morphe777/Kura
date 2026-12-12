# Test T-FS en une commande (Mac mini, ~3 minutes)

**But.** Vérifier que Kura, dans Docker, voit **tout de suite** une note modifiée sur le Mac (Obsidian, iCloud), et inversement. Sinon un agent pourrait réécrire une note à partir d'une version périmée. Tant que ce test n'est pas **OK** : jetons en lecture seule uniquement.

**Où.** Sur le **Mac mini** (là où tournent Docker et le vault), dans l'app **Terminal**. Pas dans la console Portainer.

## Lancer

```sh
bash <(docker run --rm --entrypoint cat morphe777/kura:0.6.2 /app/tfs.sh)
```

Le script :
1. crée le dossier de test **`Kura-TFS`** dans iCloud, à côté du vault « Perso » (jamais dans le vault) ;
2. lance lui-même un conteneur Kura de test (même image que `kura-mcp`) ;
3. te demande **une seule action**, à l'étape 2 : dans Obsidian, ouvrir le coffre `Kura-TFS`, ouvrir la note `kura-selftest › obsidian`, taper une ligne, attendre 2 secondes. La première fois, ouvrir `Kura-TFS` via le sélecteur de coffres › ouvrir un dossier comme coffre › iCloud Drive › Obsidian › Kura-TFS ;
4. affiche **`T-FS : OK`** ou **`T-FS : ÉCHEC`**, puis supprime le conteneur et le dépôt git de test.

## Résultat

- **OK** → étape suivante : activer l'ajout automatique du front matter (`deploy/README.md`, « Passage à 0.6 »), puis les jetons en écriture. Le coffre `Kura-TFS` peut être supprimé.
- **ÉCHEC** → aucun jeton en écriture. Copier tout ce qu'affiche le Terminal et me l'envoyer. Échec aux étapes 1 ou 2 : piste OrbStack, puis repli natif (`deploy/native/`).
- Relancer : la même commande.

## Ce que le test vérifie

| Étape | Vérification |
|---|---|
| 1 | 20 modifications faites sur le Mac, chacune visible **immédiatement** dans le conteneur |
| 2 | ton édition Obsidian visible dans le conteneur en moins de 2 s |
| 3 | un fichier écrit par le conteneur est relu à l'identique et modifiable par le Mac |
| 4 | un commit git fait par le conteneur est visible côté Mac |

La durée d'une réindexation complète n'est plus testée ici : la prod l'écrit dans ses logs à chaque scan (`duration_s`).

## Pour le développement

`tests/tfs/tfs.sh --host-only <dossier> …` ne joue que la partie Mac (le conteneur se lance à part avec `kura selftest fs`) : utilisé par `tests/test_ops.py`. Le parcours complet est testé par `tests/container/test_container.py::test_selftest_fs_one_command_from_image`.

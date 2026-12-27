# Assistant de sauvegarde

Utilitaire Windows pour des sauvegardes régulières sur trois supports identiques :
Google Drive et deux disques durs externes.

1. **Checklist du PC** : il scanne le PC et liste les dossiers. Tu ranges toi-même les fichiers
   dans ta structure d'archivage sur le Drive, puis tu coches. Au scan suivant, seuls les
   fichiers nouveaux ou modifiés reviennent dans « À traiter ».
2. **Synchronisation** : il compare le Drive (la référence) à chaque disque, montre les écarts,
   puis copie ce que tu valides.

## Installation

Dans l'onglet **Actions** du dépôt, ouvre la dernière exécution verte de « Windows » et télécharge
**AssistantSauvegarde** (connexion à GitHub nécessaire). Dézippe et lance l'exécutable. Il n'est
pas signé : Windows peut afficher un avertissement au premier lancement.

Ou, avec Python 3.12 ou plus : `python -m backup_helper`. Aucune dépendance à installer.

## Première utilisation (onglet Réglages)

1. **Google Drive** : le dossier qui contient ta structure, par exemple `G:\Mon Drive`.
2. **Disques 1 et 2** : sur chacun, le dossier qui contient (ou contiendra) cette même structure.
   Le disque est ensuite reconnu à son numéro de série, même si sa lettre change.
3. **Dossiers d'archivage** : les dossiers du Drive à dupliquer sur les disques.
4. **Emplacements à scanner** : les disques internes sont proposés d'office.

## Ce que fait l'outil, et ce qu'il ne fait pas

- **Il ne supprime jamais un fichier.** Un fichier retiré du Drive reste sur les disques et apparaît
  dans « En plus ici ». Conséquence : un fichier renommé ou déplacé y laisse aussi son ancienne copie.
- Un fichier modifié **remplace** l'ancienne copie ; l'ancienne version n'est pas conservée.
- Rien n'est copié sans confirmation. Un fichier plus récent sur un disque n'est jamais écrasé d'office.
- Chaque copie est relue avant de remplacer la précédente.
- La vérification normale compare taille et date. **Contrôle complet** relit tout le contenu et
  détecte un fichier abîmé ; à faire de temps en temps. Si le Drive est en mode « streaming »,
  cela télécharge les fichiers.
- « Synchronisé » signifie que le Drive **vu depuis ce PC** et les disques sont identiques. L'envoi vers
  le cloud est fait par Google : vérifie que son icône indique que tout est à jour.
- Cocher un dossier lance une recherche par nom et taille dans l'archive et signale les absents.
- Le scan ignore Windows, les programmes, `node_modules` et `AppData`. Certaines données peuvent se
  trouver dans `AppData` (sauvegardes de jeux, profils de messagerie) : pense à les archiver à part.

## Google Docs, Sheets et Slides (facultatif)

Sur le PC, ce ne sont que des raccourcis. L'outil peut les exporter sur les disques en Word, Excel ou
PowerPoint, sous le nom `Nom (export Google).docx`. Les formulaires, cartes et sites ne sont pas
exportables : ils sont seulement comptés.

Configuration, une seule fois, sur [console.cloud.google.com](https://console.cloud.google.com) :

1. Crée un projet, puis active **Google Drive API** (APIs & Services → Library).
2. **Google Auth Platform** → Get started : audience **External**, puis ajoute ton adresse dans **Test users**.
   Laisse l'application en mode **Testing**.
3. **Data access** : ajoute le scope `.../auth/drive.readonly`.
4. **Clients → Create client** → type **Desktop app** → télécharge le JSON.
5. Dans les réglages de l'outil : « Choisir le fichier client Google ».

Garde ce JSON hors de ce dépôt et ne le partage pas. À chaque export, clique sur « Connecter Google » :
l'accès est en **lecture seule**, dure environ une heure et n'est jamais écrit sur le disque.
Google affiche un avertissement « application non validée », normal pour une application personnelle.

## Développement

    pip install pytest
    python -m pytest

Réglages et coches : `%APPDATA%\BackupHelper`.

# Assistant de sauvegarde

Utilitaire Windows pour des sauvegardes régulières : une cible (par exemple sur Google Drive)
et autant de disques de sauvegarde que tu veux.

1. **Trier un disque** : choisis un disque ou un dossier à scanner, coche les dossiers ou fichiers à
   garder, puis « Transférer la sélection » pour les ranger dans le bon dossier de la **cible backup**.
2. **Synchronisation** : l'outil compare la cible à chaque disque externe, montre les écarts, puis
   copie ce que tu valides.

## Installation

Télécharge `AssistantSauvegarde-<version>.exe` depuis la page
[Releases](https://github.com/armandlot/claude_backup-helper/releases) et lance-le. Il n'est pas signé :
Windows peut afficher un avertissement au premier lancement.

Ou, avec Python 3.12 ou plus : `python -m backup_helper`. Aucune dépendance à installer.

## Première utilisation

1. **Cible backup** (en haut de l'onglet 1) : le dossier qui contient ta structure d'archivage, par
   exemple un dossier de `G:\Mon Drive`.
2. **Disque ou dossier à scanner** : `C:\`, `D:\`… puis « Scanner ». La cible elle-même est exclue du scan.
3. Coche dans la colonne « Transférer », procède par petits lots : un lot, une destination. Un dossier
   coché est recopié avec son nom et ses sous-dossiers. La dernière destination est proposée d'office.
   Un clic déplie un dossier ou coche un fichier ; un double clic l'ouvre dans l'Explorateur.
4. Dans l'onglet Réglages, ajoute tes disques de sauvegarde externes (pas les disques à trier). Chacun est reconnu à son
   numéro de série, même si sa lettre change.

Si la cible contient aussi autre chose que tes archives (tout `Mon Drive`, par exemple), indique les
dossiers concernés dans « Se limiter à ces dossiers de la cible ».

## Ce que fait l'outil, et ce qu'il ne fait pas

- **Il ne supprime jamais un fichier.** Le transfert copie : l'original reste sur le PC. Un fichier retiré de la cible reste sur les disques et apparaît
  dans « En plus ici ». Conséquence : un fichier renommé ou déplacé y laisse aussi son ancienne copie.
- À la synchronisation, un fichier modifié **remplace** l'ancienne copie ; l'ancienne version n'est pas conservée.
- Rien n'est copié sans confirmation. Un fichier plus récent sur un disque n'est jamais écrasé d'office.
- Chaque copie est relue avant de remplacer la précédente.
- La vérification normale compare taille et date. **Contrôle complet** relit tout le contenu et
  détecte un fichier abîmé ; à faire de temps en temps. Si le Drive est en mode « streaming »,
  cela télécharge les fichiers.
- « Synchronisé » signifie que la cible **vue depuis ce PC** et les disques sont identiques. Si elle est sur Google Drive, l'envoi vers
  le cloud est fait par Google : vérifie que son icône indique que tout est à jour.
- « Sauvegardé » signifie qu'un fichier de même nom, taille et date existe dans la cible, qu'il vient d'y être
  transféré, ou que tu l'as marqué ainsi. Un fichier modifié ensuite revient « À traiter ».
- Au transfert, un fichier de même nom mais de contenu différent n'est jamais remplacé sans te le demander.
- Le scan passe les noms listés dans les Réglages (au départ : Windows, programmes, `AppData`…), que tu peux
  modifier. Certaines données peuvent se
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

Réglages et marquages : `%APPDATA%\BackupHelper`.

### Publier une version

Change `__version__` dans `backup_helper/__init__.py`, ajoute la section correspondante dans `CHANGELOG.md`,
puis pousse. Si les tests Windows passent, GitHub crée le tag et la release avec l'exécutable. Sans changement de
version, rien n'est publié.

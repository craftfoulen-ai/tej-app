# RS Déclar — Factures fournisseurs & télédéclaration des retenues à la source (Tunisie)

Application web de saisie des factures fournisseurs et de génération du fichier
de télédéclaration des retenues à la source au format **TEJ (TEJDeclarationRS v1.0)**.

## Modèle de données

- **Déclarant** : matricule fiscal (7 chiffres + lettre), catégorie PM/PP, coordonnées.
- **Bénéficiaires (fournisseurs)** : identification par matricule fiscal, CIN,
  passeport, carte de séjour ou autre identifiant fiscal ; **Code TVA** et
  **Catégorie** (exactement une lettre, affichés après l'identifiant) ;
  résidence, pays (ISO 3166), contact.
- **Facture** : bénéficiaire/fournisseur, numéro, date de facture,
  **Total HT, Total TVA, Timbre fiscal, Total TTC** (calculés),
  statut « En instance » / « Payée », et une colonne **Facture** qui stocke
  le fichier PDF joint depuis le panneau « Importer depuis un PDF (OCR par
  zones) » (consultable en un clic depuis la liste des factures).
- **Lignes de facture** : chaque facture contient au moins une ligne avec
  **taux TVA (0, 7, 13 ou 19 %), montant HT, TVA** (calculée).

`Total TTC = Total HT + Total TVA + Timbre fiscal`.

## Code opération

Le menu **« Code opération »** contient la table des natures de paiements
soumises à RS (pré-remplie avec les 47 codes officiels RS1 → RS11) avec une
colonne **Taux en pourcentage** modifiable et une colonne **Choix** (case à
cocher) : **seuls les codes cochés** apparaissent dans le sélecteur
« Code opération » du paiement. Actions par ligne : **Voir**, **Éditer**,
**Supprimer** (+ « Nouveau code »). Le taux RS du paiement est pré-rempli
avec le taux saisi dans la table (modifiable au paiement) et l'**Assiette
RS est par défaut « Montant TTC »**. Droits par module : lecture,
écriture (ajout/édition/coche), suppression.

La fenêtre de connexion utilise l'affiche fiscale tunisienne fournie comme
image de fond (`static/login-bg.png`).

## Paiement et retenue à la source

Le paiement est géré dans le menu **« Paiement »** (séparé de la facture) :

1. choix du **déclarant** et du **bénéficiaire/fournisseur à payer** ;
2. affichage de ses factures **« En instance »** et sélection des factures à régler
   (un paiement peut couvrir plusieurs factures) ;
3. saisie de la **date de paiement**, du **code opération** (RS1 → RS11), du
   **taux RS** (pré-rempli à titre indicatif, modifiable), de l'**assiette**
   (montant HT ou TTC y compris TVA) et des options **CNPC / prise en charge**.

Une **référence de paiement unique de 14 caractères** est générée
automatiquement (format `PAY` + AAMMJJ + 5 caractères aléatoires, ex :
`PAY251103X7K2A`) ; elle sert de `Ref_certif_chez_declarant` dans le fichier XML.

Les factures réglées passent « Payée » (lignes non modifiables). Un paiement
non déclaré peut être annulé : les factures repassent « En instance ».

La RS est calculée par ligne en millimes (arrondi arithmétique) ;
le timbre fiscal n'est pas soumis à RS.

## Déclaration

Page « Déclaration RS » : choix du déclarant, de l'acte de dépôt
(initiale / rectificative), de l'année et du mois de paiement. Le fichier XML
`DeclarationsRS` généré contient :

- un `Certificat` par **paiement** (bénéficiaire, date de paiement,
  référence de paiement sur 14 caractères),
- une `Operation` par ligne de chaque facture réglée (HT, TVA, TTC, taux RS,
  montant RS, net servi),
- les totaux par certificat (`TotalPayement`, TTC y compris timbres),
- les paiements à annuler pour les déclarations rectificatives.

## Lancement

```bash
pip install -r requirements.txt
python app.py
```

Puis ouvrir http://127.0.0.1:5000

## Import PDF par OCR (zones)

Les formulaires « Bénéficiaires » et « Nouvelle facture » incluent un panneau
« Importer depuis un PDF (OCR par zones) » :

1. Choisir un fichier PDF (les pages se feuilletent avec ‹ / ›, zoom +/−) ;
2. Dessiner une zone à la souris sur la page, l'associer à un champ
   (nom, identifiant, adresse… / numéro, date, timbre…) : la valeur reconnue
   remplit automatiquement le champ du formulaire ;
3. « Scanner toutes les pages » parcourt toutes les feuilles du PDF avec les
   zones définies et propose, page par page, toutes les valeurs reconnues.

L'OCR s'exécute intégralement dans le navigateur (pdf.js + Tesseract.js
chargés depuis un CDN : une connexion internet est requise à l'utilisation).
Aucun document n'est envoyé au serveur.

Sur les formulaires facture (création et ajout de ligne), le PDF choisi dans
le panneau OCR est **joint automatiquement à la facture** : il apparaît dans
la colonne « Facture » de la liste et s'ouvre via `/factures/<id>/pdf`.
Seuls les fichiers PDF véritables (extension `.pdf` et en-tête `%PDF`) sont
acceptés ; la pièce jointe est remplacée à chaque nouveau PDF choisi.

## Authentification

L'application est protégée par une connexion : au premier lancement, un
compte administrateur est créé avec `admin` / `admin` (**à changer
immédiatement**). Les mots de passe sont stockés hachés (Werkzeug). La clé de
session est générée dans `.secret_key` (ou fournie par la variable
d'environnement `SECRET_KEY`).

Le **menu utilisateur** en bas de la barre latérale (avatar + identifiant)
ouvre un menu déroulant avec **Changer le mot de passe** (vérification du mot
de passe actuel, confirmation requise, 6 caractères minimum) et
**Déconnexion**.

## Administration

Menu réservé aux administrateurs, avec deux sous-menus :

- **Utilisateurs** : liste, création (identifiant + mot de passe + rôle),
  changement de mot de passe, suppression (impossible de supprimer son
  propre compte ou le dernier administrateur) ;
- **Droits d'accès** : par utilisateur, pour **chaque module** (tableau de
  bord, déclarant, bénéficiaires, factures, paiement, déclaration RS,
  sauvegarde/restauration) on choisit les droits **lecture / écriture /
  suppression**. Le menu latéral n'affiche que les modules où l'utilisateur
  a au moins la lecture, les boutons d'ajout/modification sont masqués sans
  droit d'écriture, les boutons de suppression sans droit de suppression,
  et toute route non autorisée est refusée côté serveur. Le module
  **Sauvegarde/Restauration** peut être octroyé à un utilisateur non admin
  (lecture = consultation/téléchargement, écriture = créer/restaurer une
  sauvegarde, suppression = supprimer une sauvegarde) ; le sous-menu
  **Utilisateurs** reste réservé aux administrateurs. Les administrateurs
  ont tous les droits ; l'ancien format (modules seuls) reste accepté =
  tous les droits ;
- **Sauvegarde/Restauration** : copie de `rs.db` dans `backups/`, liste des
  sauvegardes avec téléchargement, restauration et suppression, et
  restauration depuis un fichier téléversé (validé : en-tête SQLite,
  intégrité, tables requises). Avant chaque restauration, l'état courant
  est automatiquement sauvegardé.

## Données de référence

Extraites des schémas officiels fournis (voir `scripts/extract_data.py`) :

| Fichier | Contenu |
|---|---|
| `data/codes_operations.json` | 47 codes d'opérations RS1 → RS11 + taux indicatifs (initialise la table Code opération) |
| `data/pays.json` | 247 codes pays ISO 3166 (alpha-2, sans « TN ») |
| `data/devises.json` | 179 devises ISO 4217 (sans « TND ») |

> **Note** : les taux RS pré-remplis sont **indicatifs** et modifiables au
> paiement ; vérifiez les taux applicables au moment de la déclaration
> (barème IRPP pour les salaires RS10_000001, etc.).

## Migration

Une base créée avec une version antérieure du modèle est automatiquement
renommée en `rs.db-old-<horodatage>` au premier lancement (aucune donnée
n'est perdue, mais elle doit être resaisie dans le nouveau format).

# RS Déclar — Télédéclaration des retenues à la source (Tunisie)

Application web de saisie et de génération du fichier de télédéclaration
des retenues à la source au format **TEJ (TEJDeclarationRS v1.0)**.

## Fonctionnalités

- **Déclarant** : matricule fiscal (7 chiffres + lettre), catégorie PM/PP, coordonnées.
- **Bénéficiaires** : identification par matricule fiscal, CIN, passeport,
  carte de séjour ou autre identifiant fiscal ; résidence, pays (ISO 3166), contact.
- **Factures** : certificats de paiement (référence déclarant, date de paiement,
  devise ISO 4217 + taux de change).
- **Lignes de facture** : opérations codifiées RS1 → RS11, CNPC, prise en charge,
  montant HT, TVA (7/13/19 %), taux RS, assiette HT/TTC, taxes additionnelles.
  Tous les montants sont calculés et stockés **en millimes** (arrondi arithmétique),
  comme l'exige le XSD.
- **Génération XML** : `DeclarationsRS` conforme au XSD, avec
  `AjouterCertificats` / `AnnulerCertificats`, totaux par certificat,
  montants en devises le cas échéant.

## Lancement

```bash
pip install -r requirements.txt
python app.py
```

Puis ouvrir http://127.0.0.1:5000

## Données de référence

Extraites des schémas officiels fournis (voir `scripts/extract_data.py`) :

| Fichier | Contenu |
|---|---|
| `data/codes_operations.json` | 47 codes d'opérations RS1 → RS11 + taux indicatifs |
| `data/pays.json` | 247 codes pays ISO 3166 (alpha-2, sans « TN ») |
| `data/devises.json` | 179 devises ISO 4217 (sans « TND ») |

> **Note** : les taux RS pré-remplis sont **indicatifs** et modifiables ligne par
> ligne ; vérifiez les taux applicables au moment de la déclaration (barème IRPP
> pour les salaires RS10_000001, etc.).

## Régénérer les données depuis les XSD

```bash
python scripts/extract_data.py <TEJRSCodesOperations.xsd> <TEJISOPaysDevises.xsd>
```

## Base de données

SQLite (`rs.db`), créée automatiquement au démarrage avec les tables
`declarant`, `beneficiaire`, `facture`, `ligne_facture`.

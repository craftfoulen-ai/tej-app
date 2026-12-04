"""Application web de gestion des factures fournisseurs, des paiements et de
télédéclaration des retenues à la source (Tunisie).

Tables : declarant, beneficiaire, facture, ligne_facture, paiement.
  - Facture : bénéficiaire/fournisseur, numéro, date, Total HT, Total TVA,
    Timbre, Total TTC, statut (En instance / Payée).
  - Ligne : taux TVA (0 / 7 / 13 / 19), montant HT, TVA.
  - Paiement : menu dédié — choix du fournisseur, sélection de ses factures
    « En instance », référence de paiement sur 14 caractères, date de paiement
    et paramètres RS (code opération RS1→RS11, taux, assiette, CNPC,
    prise en charge).
Génère le fichier XML DeclarationsRS conforme aux schémas officiels :
  - TEJDeclarationRS_v1.0.xsd
  - TEJRSCodesOperations_v1.0.xsd
  - TEJISOPaysDevises.xsd
"""
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import string
import xml.etree.ElementTree as ET
from datetime import date, datetime
from xml.sax.saxutils import escape

from flask import (Flask, Response, abort, flash, g, redirect, render_template,
                   request, send_file, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "rs.db")
DATA_DIR = os.path.join(BASE, "data")
BACKUP_DIR = os.path.join(BASE, "backups")
UPLOADS_DIR = os.path.join(BASE, "uploads")
SECRET_FILE = os.path.join(BASE, ".secret_key")

app = Flask(__name__)
if os.environ.get("SECRET_KEY"):
    app.secret_key = os.environ["SECRET_KEY"]
else:
    try:
        with open(SECRET_FILE, encoding="utf-8") as _f:
            app.secret_key = _f.read().strip()
    except FileNotFoundError:
        app.secret_key = secrets.token_hex(32)
        with open(SECRET_FILE, "w", encoding="utf-8") as _f:
            _f.write(app.secret_key)

# ---------------------------------------------------------------------------
# Données de référence
# ---------------------------------------------------------------------------

def _load(name):
    with open(os.path.join(DATA_DIR, name), encoding="utf-8") as f:
        return json.load(f)


CODES_OPERATIONS = _load("codes_operations.json")
PAYS = _load("pays.json")
OPS_BY_CODE = {o["code"]: o for o in CODES_OPERATIONS}


def libelle_operation(code):
    r = query("SELECT libelle FROM code_operation WHERE code=?", (code,), one=True)
    return r["libelle"] if r else ""
PAYS_BY_CODE = {p["code"]: p["libelle"] for p in PAYS}
TAUX_TVA = [0, 7, 13, 19]

STATUT_LABELS = {"en_instance": "En instance", "payee": "Payée"}
STATUT_BADGE = {"en_instance": "badge-warn", "payee": "badge-ok"}
TYPE_IDENTIFIANT_LABELS = {
    1: "Matricule fiscal", 2: "CIN", 3: "Passeport", 4: "Carte de séjour", 5: "Autre identifiant fiscal",
}

REGEX_MF = re.compile(r"^\d{7}[A-Z]$")
REGEX_LETTER = re.compile(r"^[A-Z]$")
REGEX_CIN = re.compile(r"^\d{8}$")
REGEX_EMAIL = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")
REGEX_ANNEE = re.compile(r"^20\d{2}$")
LONGUEUR_REFERENCE = 14
DROITS_MODULES = [
    ("dashboard", "Tableau de bord"),
    ("declarant", "Déclarant"),
    ("beneficiaires", "Bénéficiaires"),
    ("factures", "Factures"),
    ("paiements", "Paiement"),
    ("declaration", "Déclaration RS"),
    ("codes_operation", "Code opération"),
    ("sauvegarde", "Sauvegarde/Restauration"),
]
PERM_LEC, PERM_ECR, PERM_SUP = "r", "w", "d"
PERM_LIBELLES = {"r": "lecture", "w": "écriture", "d": "suppression"}
DROITS_DEFAUT = ",".join(f"{m}:{PERM_LEC}{PERM_ECR}{PERM_SUP}" for m, _ in DROITS_MODULES)
MODULE_PAR_PREFIXE = (
    ("administration_sauvegarde", "sauvegarde"),
    ("sauvegarde", "sauvegarde"),
    ("sauvegarder", "sauvegarde"),
    ("restaurer_upload", "sauvegarde"),
    ("utilisateur", "administration"),
    ("administration", "administration"),
    ("declarant", "declarant"),
    ("beneficiaire", "beneficiaires"),
    ("facture", "factures"),
    ("ligne", "factures"),
    ("paiement", "paiements"),
    ("declaration", "declaration"),
    ("codes_operation", "codes_operation"),
    ("dashboard", "dashboard"),
)
ENDPOINT_PAR_MODULE = {
    "sauvegarde": "administration_sauvegarde",
    "codes_operation": "codes_operation_list",
    "declarant": "declarant_list",
    "beneficiaires": "beneficiaire_list",
    "factures": "facture_list",
    "paiements": "paiement_list",
    "declaration": "declaration",
}

# ---------------------------------------------------------------------------
# Base de données
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS declarant (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    matricule_fiscal TEXT NOT NULL UNIQUE,
    categorie TEXT NOT NULL CHECK (categorie IN ('PP','PM')),
    raison_sociale TEXT NOT NULL,
    adresse TEXT NOT NULL,
    email TEXT NOT NULL,
    telephone TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS beneficiaire (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type_identifiant INTEGER NOT NULL CHECK (type_identifiant BETWEEN 1 AND 5),
    identifiant TEXT NOT NULL,
    code_tva TEXT NOT NULL DEFAULT '',
    categorie_fiscale TEXT NOT NULL DEFAULT '',
    date_naissance TEXT,
    pays TEXT,
    resident INTEGER NOT NULL DEFAULT 1 CHECK (resident IN (0,1)),
    categorie TEXT NOT NULL CHECK (categorie IN ('PP','PM')),
    nom TEXT NOT NULL,
    adresse TEXT NOT NULL,
    activite TEXT,
    email TEXT NOT NULL,
    telephone TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS code_operation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    libelle TEXT NOT NULL,
    taux REAL NOT NULL DEFAULT 0 CHECK (taux >= 0 AND taux <= 100),
    choix INTEGER NOT NULL DEFAULT 1 CHECK (choix IN (0,1))
);
CREATE TABLE IF NOT EXISTS paiement (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    declarant_id INTEGER NOT NULL REFERENCES declarant(id),
    beneficiaire_id INTEGER NOT NULL REFERENCES beneficiaire(id),
    reference TEXT NOT NULL UNIQUE,
    date_paiement TEXT NOT NULL,
    code_operation TEXT NOT NULL,
    taux_rs REAL NOT NULL,
    base_rs TEXT NOT NULL DEFAULT 'HT' CHECK (base_rs IN ('HT','TTC')),
    cnpc INTEGER NOT NULL DEFAULT 0 CHECK (cnpc IN (0,1)),
    p_charge INTEGER NOT NULL DEFAULT 0 CHECK (p_charge IN (0,1)),
    declaration_etat TEXT CHECK (declaration_etat IN ('declare','annule'))
);
CREATE TABLE IF NOT EXISTS facture (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    declarant_id INTEGER NOT NULL REFERENCES declarant(id),
    beneficiaire_id INTEGER NOT NULL REFERENCES beneficiaire(id),
    numero TEXT NOT NULL,
    date_facture TEXT NOT NULL,
    timbre INTEGER NOT NULL DEFAULT 1000,
    statut TEXT NOT NULL DEFAULT 'en_instance' CHECK (statut IN ('en_instance','payee')),
    paiement_id INTEGER REFERENCES paiement(id),
    fichier_pdf TEXT NOT NULL DEFAULT '',
    UNIQUE (declarant_id, numero)
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0 CHECK (is_admin IN (0,1)),
    droits TEXT NOT NULL DEFAULT 'dashboard,declarant,beneficiaires,factures,paiements,declaration'
);
CREATE TABLE IF NOT EXISTS ligne_facture (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facture_id INTEGER NOT NULL REFERENCES facture(id) ON DELETE CASCADE,
    montant_ht INTEGER NOT NULL,
    taux_tva REAL NOT NULL CHECK (taux_tva IN (0, 7, 13, 19)),
    montant_tva INTEGER NOT NULL DEFAULT 0,
    montant_ttc INTEGER NOT NULL DEFAULT 0
);
"""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='facture'").fetchone()
    if exists:
        cols = {r[1] for r in db.execute("PRAGMA table_info(facture)")}
        if "paiement_id" not in cols:
            db.close()
            os.replace(DB_PATH, DB_PATH + "-old-" + datetime.now().strftime("%Y%m%d%H%M%S"))
            db = sqlite3.connect(DB_PATH)
    db.executescript(SCHEMA)
    colonnes_users = {r[1] for r in db.execute("PRAGMA table_info(users)")}
    if "droits" not in colonnes_users:
        db.execute("ALTER TABLE users ADD COLUMN droits TEXT NOT NULL DEFAULT '" + DROITS_DEFAUT + "'")
    colonnes_benef = {r[1] for r in db.execute("PRAGMA table_info(beneficiaire)")}
    for col in ("code_tva", "categorie_fiscale"):
        if col not in colonnes_benef:
            db.execute(f"ALTER TABLE beneficiaire ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    colonnes_codes = {r[1] for r in db.execute("PRAGMA table_info(code_operation)")}
    if "choix" not in colonnes_codes:
        db.execute("ALTER TABLE code_operation ADD COLUMN choix INTEGER NOT NULL DEFAULT 1")
    colonnes_facture = {r[1] for r in db.execute("PRAGMA table_info(facture)")}
    if "fichier_pdf" not in colonnes_facture:
        db.execute("ALTER TABLE facture ADD COLUMN fichier_pdf TEXT NOT NULL DEFAULT ''")
    if db.execute("SELECT COUNT(*) FROM code_operation").fetchone()[0] == 0:
        for c in CODES_OPERATIONS:
            db.execute("INSERT OR IGNORE INTO code_operation (code, libelle, taux) VALUES (?,?,?)",
                       (c["code"], c["libelle"], float(c.get("taux_indicatif") or 0)))
    if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        db.execute("INSERT INTO users (username, password_hash, is_admin) VALUES (?,?,1)",
                   ("admin", generate_password_hash("admin")))
    db.commit()
    db.close()


# ---------------------------------------------------------------------------
# Montants (millimes, arrondi arithmétique)
# ---------------------------------------------------------------------------

@app.template_filter("date_fr")
def date_fr(value):
    """Convertit une date stockée JJ/MM/AAAA vers AAAA-MM-JJ pour <input type=date>."""
    try:
        return datetime.strptime(value, "%d/%m/%Y").strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return ""


def round_millimes(value):
    return int(math.floor(value + 0.5))


def parse_dinars(text):
    """'1 500,500' / '1500.5' -> millimes (int)."""
    if text is None:
        return None
    s = str(text).strip().replace("\u00a0", "").replace(" ", "")
    if not s:
        return None
    s = s.replace(",", ".")
    try:
        return round_millimes(float(s) * 1000)
    except ValueError:
        return None


def fmt_dinars(millimes):
    if millimes is None:
        return ""
    sign = "-" if millimes < 0 else ""
    m = abs(int(millimes))
    return f"{sign}{m // 1000:,}.{m % 1000:03d}".replace(",", " ")


def compute_ligne(data):
    """Calcule TVA et TTC (millimes) d'une ligne de facture."""
    ht = int(data["montant_ht"])
    taux_tva = float(data["taux_tva"])
    montant_tva = round_millimes(ht * taux_tva / 100.0)
    return {"montant_tva": montant_tva, "montant_ttc": ht + montant_tva}


def facture_totals(fac):
    lignes = fac["lignes"]
    ht = sum(l["montant_ht"] for l in lignes)
    tva = sum(l["montant_tva"] for l in lignes)
    timbre = int(fac["timbre"])
    ttc = ht + tva + timbre
    return {"ht": ht, "tva": tva, "timbre": timbre, "ttc": ttc}


def ligne_montant_rs(ligne, paiement):
    base = ligne["montant_ht"]
    if paiement["base_rs"] == "TTC":
        base += ligne["montant_tva"]
    return round_millimes(base * float(paiement["taux_rs"]) / 100.0)


def paiement_totals(p):
    tot = {"ht": 0, "tva": 0, "timbre": 0, "ttc": 0, "rs": 0,
           "nb_factures": 0, "nb_lignes": 0}
    for fac in p["factures"]:
        tot["nb_factures"] += 1
        tot["timbre"] += fac["timbre"]
        for l in fac["lignes"]:
            tot["nb_lignes"] += 1
            tot["ht"] += l["montant_ht"]
            tot["tva"] += l["montant_tva"]
            tot["ttc"] += l["montant_ttc"] + fac["timbre"]
            tot["rs"] += ligne_montant_rs(l, p)
    tot["net"] = tot["ttc"] - tot["rs"]
    return tot

# ---------------------------------------------------------------------------
# Référence de paiement (14 caractères)
# ---------------------------------------------------------------------------

def generer_reference_paiement():
    """'PAY' + AAMMJJ + 5 caractères aléatoires = 14 caractères uniques."""
    alphabet = string.ascii_uppercase + string.digits
    while True:
        ref = ("PAY" + datetime.now().strftime("%y%m%d")
               + "".join(secrets.choice(alphabet) for _ in range(5)))
        if len(ref) != LONGUEUR_REFERENCE:
            continue
        if not query("SELECT 1 FROM paiement WHERE reference=?", (ref,), one=True):
            return ref

# ---------------------------------------------------------------------------
# Validation (règles issues des XSD)
# ---------------------------------------------------------------------------

def validate_facture_header(data):
    errors = []
    if not (data["numero"] or "").strip():
        errors.append("Numéro de facture obligatoire.")
    try:
        datetime.strptime(data["date_facture"], "%Y-%m-%d")
    except (ValueError, TypeError):
        errors.append("Date de facture invalide.")
    if data["timbre"] is None or data["timbre"] < 0:
        errors.append("Timbre fiscal invalide.")
    return errors


def validate_paiement(data):
    errors = []
    try:
        datetime.strptime(data["date_paiement"], "%Y-%m-%d")
    except (ValueError, TypeError):
        errors.append("Date de paiement invalide.")
    if not query("SELECT 1 FROM code_operation WHERE code=?", (data["code_operation"],), one=True):
        errors.append("Code opération inconnu.")
    taux_rs = data.get("taux_rs")
    if taux_rs is None or not (0 <= float(taux_rs) <= 100):
        errors.append("Taux RS invalide (0 à 100).")
    return errors


def validate_ligne(l):
    errors = []
    if l["montant_ht"] is None or l["montant_ht"] < 0:
        errors.append("Montant HT invalide.")
    if float(l["taux_tva"]) not in TAUX_TVA:
        errors.append("Taux TVA doit valoir 0, 7, 13 ou 19.")
    return errors


def validate_beneficiaire(b):
    errors = []
    t = b["type_identifiant"]
    ident = (b["identifiant"] or "").strip().upper()
    if t == 1 and not REGEX_MF.match(ident):
        errors.append("Matricule fiscal invalide (7 chiffres + lettre, ex : 1234567A).")
    if t == 2 and not REGEX_CIN.match(ident):
        errors.append("CIN invalide (8 chiffres).")
    if t in (2, 3, 4) and not b.get("date_naissance"):
        errors.append("Date de naissance obligatoire pour CIN / passeport / carte de séjour.")
    if t in (3, 4, 5) and not b.get("pays"):
        errors.append("Pays obligatoire pour passeport / carte de séjour / autre identifiant.")
    if t in (2, 3, 4) and b.get("categorie") != "PP":
        errors.append("Catégorie PP obligatoire pour CIN / passeport / carte de séjour.")
    if not REGEX_LETTER.match(b.get("code_tva") or ""):
        errors.append("Code TVA : exactement une lettre (A–Z).")
    if not REGEX_LETTER.match(b.get("categorie_fiscale") or ""):
        errors.append("Catégorie fiscale : exactement une lettre (A–Z).")
    if not (b["nom"] or "").strip():
        errors.append("Nom / raison sociale obligatoire.")
    if not (b["adresse"] or "").strip():
        errors.append("Adresse obligatoire.")
    if not REGEX_EMAIL.match(b["email"] or ""):
        errors.append("Adresse e-mail invalide.")
    if not (b["telephone"] or "").strip():
        errors.append("Téléphone obligatoire.")
    return errors


def validate_declarant(d):
    errors = []
    if not REGEX_MF.match((d["matricule_fiscal"] or "").strip().upper()):
        errors.append("Matricule fiscal invalide (7 chiffres + lettre, ex : 1234567A).")
    if not (d["raison_sociale"] or "").strip():
        errors.append("Raison sociale obligatoire.")
    if not REGEX_EMAIL.match(d["email"] or ""):
        errors.append("Adresse e-mail invalide.")
    return errors

# ---------------------------------------------------------------------------
# Génération XML DeclarationsRS (TEJDeclarationRS_v1.0)
# ---------------------------------------------------------------------------

def _el(parent, tag, text=None, **attrs):
    attrs = {k: str(v) for k, v in attrs.items() if v is not None}
    el = ET.Element(tag, attrs) if parent is None else parent.makeelement(tag, attrs)
    if text is not None:
        el.text = escape(str(text))
    if parent is not None:
        parent.append(el)
    return el


def build_operation_xml(parent, ligne, facture, paiement):
    op = _el(parent, "Operation", IdTypeOperation=paiement["code_operation"])
    _el(op, "AnneeFacturation", facture["date_facture"][:4])
    _el(op, "CNPC", paiement["cnpc"])
    _el(op, "P_Charge", paiement["p_charge"])
    _el(op, "MontantHT", ligne["montant_ht"])
    _el(op, "TauxRS", f"{float(paiement['taux_rs']):.2f}")
    if ligne["taux_tva"]:
        _el(op, "TauxTVA", f"{float(ligne['taux_tva']):.2f}")
        _el(op, "MontantTVA", ligne["montant_tva"])
    _el(op, "MontantTTC", ligne["montant_ttc"])
    montant_rs = ligne_montant_rs(ligne, paiement)
    _el(op, "MontantRS", montant_rs)
    _el(op, "MontantNetServi", ligne["montant_ttc"] - montant_rs)


def build_taxpayer_xml(parent, tag, b):
    t = _el(parent, tag)
    id_tax = _el(t, "IdTaxpayer")
    tags_map = {1: "MatriculeFiscal", 2: "CIN", 3: "Passeport", 4: "CarteSejour", 5: "AutreIdentifiantFiscal"}
    ident = _el(id_tax, tags_map[b["type_identifiant"]])
    _el(ident, "TypeIdentifiant", b["type_identifiant"])
    _el(ident, "Identifiant", (b["identifiant"] or "").strip().upper())
    if b["type_identifiant"] in (2, 3, 4):
        _el(ident, "DateNaissance", b["date_naissance"])
    if b["type_identifiant"] in (3, 4, 5):
        _el(ident, "Pays", b["pays"])
    cat = "PP" if b["type_identifiant"] in (2, 3, 4) else b["categorie"]
    _el(ident, "CategorieContribuable", cat)
    _el(t, "Resident", b["resident"])
    _el(t, "NometprenonOuRaisonsociale", b["nom"])
    _el(t, "Adresse", b["adresse"])
    if (b["activite"] or "").strip():
        _el(t, "Activite", b["activite"])
    contact = _el(t, "InfosContact")
    _el(contact, "AdresseMail", b["email"])
    _el(contact, "NumTel", b["telephone"])


def build_declaration_xml(declarant, annee, mois, acte_depot,
                          paiements_ajout, paiements_annul):
    root = _el(None, "DeclarationsRS", VersionSchema="1.0")

    dec = _el(root, "Declarant")
    _el(dec, "TypeIdentifiant", 1)
    _el(dec, "Identifiant", declarant["matricule_fiscal"].upper())
    _el(dec, "CategorieContribuable", declarant["categorie"])

    ref = _el(root, "ReferenceDeclaration")
    _el(ref, "ActeDepot", acte_depot)
    _el(ref, "AnneeDepot", annee)
    _el(ref, "MoisDepot", mois)

    if paiements_ajout:
        ajouter = _el(root, "AjouterCertificats")
        for p in paiements_ajout:
            tot = p["totaux"]
            certif = _el(ajouter, "Certificat")
            build_taxpayer_xml(certif, "Beneficiaire", p["beneficiaire"])
            _el(certif, "DatePayement",
                datetime.strptime(p["date_paiement"], "%Y-%m-%d").strftime("%d/%m/%Y"))
            _el(certif, "Ref_certif_chez_declarant", p["reference"])
            liste = _el(certif, "ListeOperations")
            for fac in p["factures"]:
                for l in fac["lignes"]:
                    build_operation_xml(liste, l, fac, p)
            total = _el(certif, "TotalPayement")
            _el(total, "TotalMontantHT", tot["ht"])
            _el(total, "TotalMontantTVA", tot["tva"])
            _el(total, "TotalMontantTTC", tot["ttc"])
            _el(total, "TotalMontantRS", tot["rs"])
            _el(total, "TotalMontantNetServi", tot["net"])

    if paiements_annul:
        annuler = _el(root, "AnnulerCertificats")
        for p in paiements_annul:
            c = _el(annuler, "Certificat")
            _el(c, "Ref_certif_chez_declarant", p["reference"])

    from xml.dom import minidom
    return minidom.parseString(ET.tostring(root)).toprettyxml(indent="\t", encoding="UTF-8").decode("utf-8")

# ---------------------------------------------------------------------------
# Accès données
# ---------------------------------------------------------------------------

def query(sql, params=(), one=False):
    cur = get_db().execute(sql, params)
    rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows


def facture_lignes(facture_id):
    return query("SELECT * FROM ligne_facture WHERE facture_id = ? ORDER BY id", (facture_id,))


def get_beneficiaire(b_id):
    return query("SELECT * FROM beneficiaire WHERE id = ?", (b_id,), one=True)


def facture_full(f_id):
    row = query("SELECT * FROM facture WHERE id = ?", (f_id,), one=True)
    if row is None:
        return None
    fac = dict(row)
    fac["lignes"] = [dict(l) for l in facture_lignes(f_id)]
    fac["totaux"] = facture_totals(fac)
    fac["beneficiaire"] = dict(get_beneficiaire(fac["beneficiaire_id"]))
    return fac


def paiement_full(p_id):
    row = query("SELECT * FROM paiement WHERE id = ?", (p_id,), one=True)
    if row is None:
        return None
    p = dict(row)
    facs = query("SELECT * FROM facture WHERE paiement_id = ? ORDER BY numero", (p_id,))
    p["factures"] = []
    for f in facs:
        fac = dict(f)
        fac["lignes"] = [dict(l) for l in facture_lignes(f["id"])]
        fac["totaux"] = facture_totals(fac)
        p["factures"].append(fac)
    p["totaux"] = paiement_totals(p)
    p["beneficiaire"] = dict(get_beneficiaire(p["beneficiaire_id"]))
    p["declarant"] = dict(query("SELECT * FROM declarant WHERE id=?", (p["declarant_id"],), one=True))
    return p

# ---------------------------------------------------------------------------
# Routes : tableau de bord
# ---------------------------------------------------------------------------

@app.route("/")
def dashboard():
    def somme_ttc(statut):
        return query(
            "SELECT COALESCE(SUM(t.ttc), 0) s FROM ("
            "SELECT f.timbre + COALESCE((SELECT SUM(l.montant_ht + l.montant_tva) "
            "FROM ligne_facture l WHERE l.facture_id = f.id), 0) AS ttc "
            "FROM facture f WHERE f.statut = ?) AS t", (statut,), one=True)["s"]

    mois_courant = date.today().strftime("%Y-%m")
    rs_mois = 0
    for p in query("SELECT id FROM paiement WHERE strftime('%Y-%m', date_paiement) = ?",
                   (mois_courant,)):
        pf = paiement_full(p["id"])
        if pf:
            rs_mois += pf["totaux"]["rs"]
    stats = {
        "declarants": query("SELECT COUNT(*) c FROM declarant", one=True)["c"],
        "beneficiaires": query("SELECT COUNT(*) c FROM beneficiaire", one=True)["c"],
        "factures_en_instance": query(
            "SELECT COUNT(*) c FROM facture WHERE statut='en_instance'", one=True)["c"],
        "somme_en_instance": somme_ttc("en_instance"),
        "somme_payees": somme_ttc("payee"),
        "somme_totale": somme_ttc("en_instance") + somme_ttc("payee"),
        "rs_mois": rs_mois,
    }
    dernieres = query(
        "SELECT f.*, b.nom AS fournisseur, d.raison_sociale AS declarant, p.reference AS paiement_ref "
        "FROM facture f "
        "JOIN beneficiaire b ON b.id = f.beneficiaire_id "
        "JOIN declarant d ON d.id = f.declarant_id "
        "LEFT JOIN paiement p ON p.id = f.paiement_id "
        "ORDER BY f.id DESC LIMIT 8")
    dernieres = [dict(f) for f in dernieres]
    for f in dernieres:
        f["lignes"] = [dict(l) for l in facture_lignes(f["id"])]
        f["totaux"] = facture_totals(f)
    return render_template("dashboard.html", stats=stats, dernieres=dernieres,
                           fmt=fmt_dinars, statut_badge=STATUT_BADGE,
                           statut_labels=STATUT_LABELS)

# ---------------------------------------------------------------------------
# Routes : déclarant
# ---------------------------------------------------------------------------

@app.route("/declarant")
def declarant_list():
    declarants = query("SELECT * FROM declarant ORDER BY id")
    edit = None
    if request.args.get("edit"):
        edit = query("SELECT * FROM declarant WHERE id = ?", (request.args["edit"],), one=True)
    return render_template("declarant.html", declarants=declarants, edit=edit)


@app.route("/declarant/save", methods=["POST"])
def declarant_save():
    refus = exiger_droit("declarant", PERM_ECR)
    if refus:
        return refus
    data = {
        "matricule_fiscal": request.form["matricule_fiscal"].strip().upper(),
        "categorie": request.form["categorie"],
        "raison_sociale": request.form["raison_sociale"].strip(),
        "adresse": request.form["adresse"].strip(),
        "email": request.form["email"].strip(),
        "telephone": request.form["telephone"].strip(),
    }
    errors = validate_declarant(data)
    if errors:
        for err in errors:
            flash(err, "error")
        return redirect(url_for("declarant_list"))
    db = get_db()
    if request.form.get("id"):
        db.execute("UPDATE declarant SET matricule_fiscal=?, categorie=?, raison_sociale=?, adresse=?, email=?, telephone=? WHERE id=?",
                   (data["matricule_fiscal"], data["categorie"], data["raison_sociale"],
                    data["adresse"], data["email"], data["telephone"], request.form["id"]))
        flash("Déclarant mis à jour.", "success")
    else:
        try:
            db.execute("INSERT INTO declarant (matricule_fiscal, categorie, raison_sociale, adresse, email, telephone) VALUES (?,?,?,?,?,?)",
                       (data["matricule_fiscal"], data["categorie"], data["raison_sociale"],
                        data["adresse"], data["email"], data["telephone"]))
            flash("Déclarant ajouté.", "success")
        except sqlite3.IntegrityError:
            flash("Ce matricule fiscal existe déjà.", "error")
    db.commit()
    return redirect(url_for("declarant_list"))


@app.route("/declarant/delete/<int:d_id>", methods=["POST"])
def declarant_delete(d_id):
    refus = exiger_droit("declarant", PERM_SUP)
    if refus:
        return refus
    db = get_db()
    used = query("SELECT COUNT(*) c FROM facture WHERE declarant_id=?", (d_id,), one=True)["c"]
    if used:
        flash("Impossible de supprimer : des factures y sont rattachées.", "error")
    else:
        db.execute("DELETE FROM declarant WHERE id=?", (d_id,))
        flash("Déclarant supprimé.", "success")
    db.commit()
    return redirect(url_for("declarant_list"))

# ---------------------------------------------------------------------------
# Routes : bénéficiaires (fournisseurs)
# ---------------------------------------------------------------------------

@app.route("/beneficiaires")
def beneficiaire_list():
    benefs = query("SELECT * FROM beneficiaire ORDER BY nom")
    return render_template("beneficiaires.html", benefs=benefs,
                           type_labels=TYPE_IDENTIFIANT_LABELS)


def beneficiaire_form(edit):
    refus = exiger_droit("beneficiaires", PERM_ECR)
    if refus:
        return refus
    if request.method == "POST":
        data = {
            "type_identifiant": int(request.form["type_identifiant"]),
            "identifiant": request.form["identifiant"].strip().upper(),
            "code_tva": request.form["code_tva"].strip().upper(),
            "categorie_fiscale": request.form["categorie_fiscale"].strip().upper(),
            "date_naissance": request.form.get("date_naissance") or None,
            "pays": request.form.get("pays") or None,
            "resident": 1 if request.form.get("resident") else 0,
            "categorie": request.form["categorie"],
            "nom": request.form["nom"].strip(),
            "adresse": request.form["adresse"].strip(),
            "activite": request.form.get("activite", "").strip(),
            "email": request.form["email"].strip(),
            "telephone": request.form["telephone"].strip(),
        }
        if data["date_naissance"]:
            data["date_naissance"] = datetime.strptime(data["date_naissance"], "%Y-%m-%d").strftime("%d/%m/%Y")
        errors = validate_beneficiaire(data)
        if errors:
            for err in errors:
                flash(err, "error")
            merged = dict(edit) if edit else {}
            merged.update(data)
            return render_template("beneficiaire_form.html", edit=merged,
                                   pays=PAYS, type_labels=TYPE_IDENTIFIANT_LABELS)
        db = get_db()
        vals = (data["type_identifiant"], data["identifiant"], data["code_tva"], data["categorie_fiscale"],
                data["date_naissance"], data["pays"],
                data["resident"], data["categorie"], data["nom"], data["adresse"], data["activite"],
                data["email"], data["telephone"])
        if edit:
            db.execute("UPDATE beneficiaire SET type_identifiant=?, identifiant=?, code_tva=?, categorie_fiscale=?, date_naissance=?, pays=?, resident=?, "
                       "categorie=?, nom=?, adresse=?, activite=?, email=?, telephone=? WHERE id=?",
                       vals + (edit["id"],))
            flash("Bénéficiaire mis à jour.", "success")
        else:
            db.execute("INSERT INTO beneficiaire (type_identifiant, identifiant, code_tva, categorie_fiscale, date_naissance, pays, resident, categorie, "
                       "nom, adresse, activite, email, telephone) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", vals)
            flash("Bénéficiaire ajouté.", "success")
        db.commit()
        return redirect(url_for("beneficiaire_list"))
    return render_template("beneficiaire_form.html", edit=edit,
                           pays=PAYS, type_labels=TYPE_IDENTIFIANT_LABELS)


@app.route("/beneficiaires/new", methods=["GET", "POST"])
def beneficiaire_new():
    return beneficiaire_form(None)


@app.route("/beneficiaires/<int:b_id>/edit", methods=["GET", "POST"])
def beneficiaire_edit(b_id):
    edit = query("SELECT * FROM beneficiaire WHERE id=?", (b_id,), one=True)
    if edit is None:
        abort(404)
    return beneficiaire_form(edit)


@app.route("/beneficiaires/delete/<int:b_id>", methods=["POST"])
def beneficiaire_delete(b_id):
    refus = exiger_droit("beneficiaires", PERM_SUP)
    if refus:
        return refus
    db = get_db()
    used = query("SELECT COUNT(*) c FROM facture WHERE beneficiaire_id=?", (b_id,), one=True)["c"]
    if used:
        flash("Impossible de supprimer : des factures y sont rattachées.", "error")
    else:
        db.execute("DELETE FROM beneficiaire WHERE id=?", (b_id,))
        flash("Bénéficiaire supprimé.", "success")
    db.commit()
    return redirect(url_for("beneficiaire_list"))

# ---------------------------------------------------------------------------
# Routes : factures
# ---------------------------------------------------------------------------

@app.route("/factures")
def facture_list():
    factures = query(
        "SELECT f.*, b.nom AS fournisseur, d.raison_sociale AS declarant, p.reference AS paiement_ref "
        "FROM facture f "
        "JOIN beneficiaire b ON b.id = f.beneficiaire_id "
        "JOIN declarant d ON d.id = f.declarant_id "
        "LEFT JOIN paiement p ON p.id = f.paiement_id "
        "ORDER BY f.date_facture DESC, f.id DESC")
    factures = [dict(f) for f in factures]
    for f in factures:
        f["lignes"] = [dict(l) for l in facture_lignes(f["id"])]
        f["totaux"] = facture_totals(f)
    return render_template("factures.html", factures=factures, fmt=fmt_dinars,
                           statut_badge=STATUT_BADGE, statut_labels=STATUT_LABELS)


def sauver_pdf_facture(fichier, f_id):
    if not fichier or not fichier.filename:
        return None
    nom = os.path.basename(fichier.filename)
    contenu = fichier.read()
    fichier.seek(0)
    if not nom.lower().endswith(".pdf") or contenu[:4] != b"%PDF":
        return False
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    fichier.save(os.path.join(UPLOADS_DIR, f"facture-{f_id}.pdf"))
    return nom


@app.route("/factures/<int:f_id>/pdf")
def facture_pdf(f_id):
    fac = query("SELECT fichier_pdf FROM facture WHERE id=?", (f_id,), one=True)
    if fac is None or not fac["fichier_pdf"]:
        abort(404)
    chemin = os.path.join(UPLOADS_DIR, f"facture-{f_id}.pdf")
    if not os.path.isfile(chemin):
        abort(404)
    return send_file(chemin, mimetype="application/pdf", download_name=fac["fichier_pdf"])


@app.route("/factures/new", methods=["GET", "POST"])
def facture_new():
    refus = exiger_droit("factures", PERM_ECR)
    if refus:
        return refus
    declarants = query("SELECT * FROM declarant ORDER BY raison_sociale")
    benefs = query("SELECT * FROM beneficiaire ORDER BY nom")
    if request.method == "POST":
        data = {
            "declarant_id": request.form["declarant_id"],
            "beneficiaire_id": request.form["beneficiaire_id"],
            "numero": request.form["numero"].strip(),
            "date_facture": request.form["date_facture"],
            "timbre": parse_dinars(request.form["timbre"]),
        }
        errors = validate_facture_header(data)
        if errors:
            for err in errors:
                flash(err, "error")
            return redirect(url_for("facture_new"))
        db = get_db()
        try:
            db.execute(
                "INSERT INTO facture (declarant_id, beneficiaire_id, numero, date_facture, timbre) "
                "VALUES (?,?,?,?,?)",
                (data["declarant_id"], data["beneficiaire_id"], data["numero"],
                 data["date_facture"], data["timbre"]))
            db.commit()
        except sqlite3.IntegrityError:
            flash("Ce numéro de facture existe déjà pour ce déclarant.", "error")
            return redirect(url_for("facture_new"))
        f_id = query("SELECT last_insert_rowid() id", one=True)["id"]
        nom_pdf = sauver_pdf_facture(request.files.get("fichier_pdf"), f_id)
        if nom_pdf is False:
            flash("Fichier joint ignoré : un fichier PDF est attendu.", "error")
        elif nom_pdf:
            db = get_db()
            db.execute("UPDATE facture SET fichier_pdf=? WHERE id=?", (nom_pdf, f_id))
            db.commit()
            flash("Facture PDF jointe.", "success")
        flash("Facture créée. Ajoutez au moins une ligne.", "success")
        return redirect(url_for("facture_detail", f_id=f_id))
    return render_template("facture_form.html", declarants=declarants, benefs=benefs,
                           today=date.today().isoformat())


@app.route("/factures/<int:f_id>")
def facture_detail(f_id):
    fac = facture_full(f_id)
    if fac is None:
        abort(404)
    paiement = paiement_full(fac["paiement_id"]) if fac["paiement_id"] else None
    op_libelle = ""
    if paiement:
        op_libelle = libelle_operation(paiement["code_operation"])
    benefs = query("SELECT * FROM beneficiaire ORDER BY nom")
    return render_template("facture_detail.html", fac=fac, paiement=paiement,
                           op_libelle=op_libelle, benefs=benefs,
                           taux_tva=TAUX_TVA,
                           fmt=fmt_dinars, today=date.today().isoformat(),
                           statut_badge=STATUT_BADGE, statut_labels=STATUT_LABELS)


@app.route("/factures/<int:f_id>/fournisseur", methods=["POST"])
def facture_fournisseur(f_id):
    refus = exiger_droit("factures", PERM_ECR)
    if refus:
        return refus
    fac = query("SELECT * FROM facture WHERE id=?", (f_id,), one=True)
    if fac is None:
        abort(404)
    if fac["statut"] != "en_instance":
        flash("Impossible de modifier le fournisseur : la facture est payée.", "error")
        return redirect(url_for("facture_detail", f_id=f_id))
    b_id = request.form.get("beneficiaire_id")
    benef = query("SELECT * FROM beneficiaire WHERE id=?", (b_id,), one=True)
    if benef is None:
        flash("Sélectionnez un fournisseur valide.", "error")
        return redirect(url_for("facture_detail", f_id=f_id))
    if str(benef["id"]) == str(fac["beneficiaire_id"]):
        return redirect(url_for("facture_detail", f_id=f_id))
    db = get_db()
    db.execute("UPDATE facture SET beneficiaire_id=? WHERE id=?", (benef["id"], f_id))
    db.commit()
    flash(f"Fournisseur de la facture {fac['numero']} modifié : {benef['nom']}.", "success")
    return redirect(url_for("facture_detail", f_id=f_id))


@app.route("/factures/<int:f_id>/delete", methods=["POST"])
def facture_delete(f_id):
    refus = exiger_droit("factures", PERM_SUP)
    if refus:
        return refus
    fac = query("SELECT * FROM facture WHERE id=?", (f_id,), one=True)
    if fac is None:
        abort(404)
    if fac["paiement_id"]:
        flash("Impossible de supprimer : la facture est réglée par un paiement.", "error")
        return redirect(url_for("facture_detail", f_id=f_id))
    db = get_db()
    db.execute("DELETE FROM ligne_facture WHERE facture_id=?", (f_id,))
    db.execute("DELETE FROM facture WHERE id=?", (f_id,))
    db.commit()
    flash("Facture supprimée.", "success")
    return redirect(url_for("facture_list"))

# ---------------------------------------------------------------------------
# Routes : lignes de facture
# ---------------------------------------------------------------------------

@app.route("/factures/<int:f_id>/lignes/add", methods=["POST"])
def ligne_add(f_id):
    refus = exiger_droit("factures", PERM_ECR)
    if refus:
        return refus
    fac = facture_full(f_id)
    if fac is None:
        abort(404)
    if fac["statut"] != "en_instance":
        flash("Facture payée : ses lignes ne sont plus modifiables.", "error")
        return redirect(url_for("facture_detail", f_id=f_id))
    data = {
        "montant_ht": parse_dinars(request.form["montant_ht"]),
        "taux_tva": request.form.get("taux_tva"),
    }
    errors = validate_ligne(data)
    if errors:
        for err in errors:
            flash(err, "error")
        return redirect(url_for("facture_detail", f_id=f_id))
    data.update(compute_ligne(data))
    db = get_db()
    db.execute(
        "INSERT INTO ligne_facture (facture_id, montant_ht, taux_tva, montant_tva, montant_ttc) "
        "VALUES (?,?,?,?,?)",
        (f_id, data["montant_ht"], float(data["taux_tva"]),
         data["montant_tva"], data["montant_ttc"]))
    db.commit()
    nom_pdf = sauver_pdf_facture(request.files.get("fichier_pdf"), f_id)
    if nom_pdf is False:
        flash("Fichier joint ignoré : un fichier PDF est attendu.", "error")
    elif nom_pdf:
        db = get_db()
        db.execute("UPDATE facture SET fichier_pdf=? WHERE id=?", (nom_pdf, f_id))
        db.commit()
        flash("Facture PDF jointe.", "success")
    flash("Ligne ajoutée.", "success")
    return redirect(url_for("facture_detail", f_id=f_id))


@app.route("/lignes/<int:l_id>/delete", methods=["POST"])
def ligne_delete(l_id):
    refus = exiger_droit("factures", PERM_SUP)
    if refus:
        return refus
    ligne = query("SELECT * FROM ligne_facture WHERE id=?", (l_id,), one=True)
    if ligne is None:
        abort(404)
    fac = query("SELECT * FROM facture WHERE id=?", (ligne["facture_id"],), one=True)
    if fac["statut"] != "en_instance":
        flash("Facture payée : ses lignes ne sont plus modifiables.", "error")
        return redirect(url_for("facture_detail", f_id=fac["id"]))
    db = get_db()
    db.execute("DELETE FROM ligne_facture WHERE id=?", (l_id,))
    db.commit()
    flash("Ligne supprimée.", "success")
    return redirect(url_for("facture_detail", f_id=fac["id"]))

# ---------------------------------------------------------------------------
# Routes : paiements
# ---------------------------------------------------------------------------

@app.route("/paiements")
def paiement_list():
    paiements = query("SELECT * FROM paiement ORDER BY date_paiement DESC, id DESC")
    paiements = [paiement_full(p["id"]) for p in paiements]
    return render_template("paiements.html", paiements=paiements, fmt=fmt_dinars,
                           op_libelle=libelle_operation)


@app.route("/paiements/nouvelle")
def paiement_nouvelle():
    refus = exiger_droit("paiements", PERM_ECR)
    if refus:
        return refus
    declarants = query("SELECT * FROM declarant ORDER BY raison_sociale")
    benefs = query("SELECT * FROM beneficiaire ORDER BY nom")
    declarant_id = request.args.get("declarant_id")
    beneficiaire_id = request.args.get("beneficiaire_id")
    factures = []
    fournisseur = None
    if declarant_id and beneficiaire_id:
        fournisseur = get_beneficiaire(beneficiaire_id)
        factures = [dict(f) for f in query(
            "SELECT * FROM facture WHERE declarant_id = ? AND beneficiaire_id = ? "
            "AND statut = 'en_instance' ORDER BY date_facture, numero",
            (declarant_id, beneficiaire_id))]
        for f in factures:
            f["lignes"] = [dict(l) for l in facture_lignes(f["id"])]
            f["totaux"] = facture_totals(f)
    return render_template("paiement_nouvelle.html",
                           declarants=declarants, benefs=benefs,
                           declarant_id=declarant_id, beneficiaire_id=beneficiaire_id,
                           fournisseur=fournisseur, factures=factures,
                           codes=[dict(r) for r in query("SELECT * FROM code_operation WHERE choix=1 ORDER BY code")],
                           fmt=fmt_dinars,
                           today=date.today().isoformat())


@app.route("/paiements/creer", methods=["POST"])
def paiement_creer():
    refus = exiger_droit("paiements", PERM_ECR)
    if refus:
        return refus
    data = {
        "declarant_id": request.form.get("declarant_id"),
        "beneficiaire_id": request.form.get("beneficiaire_id"),
        "date_paiement": request.form["date_paiement"],
        "code_operation": request.form["code_operation"],
        "taux_rs": request.form.get("taux_rs") or None,
        "base_rs": request.form.get("base_rs", "HT"),
        "cnpc": 1 if request.form.get("cnpc") else 0,
        "p_charge": 1 if request.form.get("p_charge") else 0,
    }
    errors = validate_paiement(data)
    ids_factures = [int(v) for v in request.form.getlist("factures")]
    if not ids_factures:
        errors.append("Sélectionnez au moins une facture en instance.")
    if errors:
        for err in errors:
            flash(err, "error")
        return redirect(url_for("paiement_nouvelle",
                                declarant_id=data["declarant_id"] or "",
                                beneficiaire_id=data["beneficiaire_id"] or ""))

    factures = [query("SELECT * FROM facture WHERE id=?", (i,), one=True) for i in ids_factures]
    factures = [f for f in factures if f]
    for f in factures:
        if (str(f["declarant_id"]) != str(data["declarant_id"])
                or str(f["beneficiaire_id"]) != str(data["beneficiaire_id"])
                or f["statut"] != "en_instance"):
            flash(f"La facture {f['numero']} n'est plus en instance pour ce couple déclarant/fournisseur.", "error")
            return redirect(url_for("paiement_nouvelle",
                                    declarant_id=data["declarant_id"],
                                    beneficiaire_id=data["beneficiaire_id"]))
    if not factures:
        flash("Aucune facture valide sélectionnée.", "error")
        return redirect(url_for("paiement_nouvelle",
                                declarant_id=data["declarant_id"],
                                beneficiaire_id=data["beneficiaire_id"]))

    db = get_db()
    reference = generer_reference_paiement()
    cur = db.execute(
        "INSERT INTO paiement (declarant_id, beneficiaire_id, reference, date_paiement, "
        "code_operation, taux_rs, base_rs, cnpc, p_charge) VALUES (?,?,?,?,?,?,?,?,?)",
        (data["declarant_id"], data["beneficiaire_id"], reference, data["date_paiement"],
         data["code_operation"], float(data["taux_rs"]), data["base_rs"],
         data["cnpc"], data["p_charge"]))
    paiement_id = cur.lastrowid
    for f in factures:
        db.execute("UPDATE facture SET statut='payee', paiement_id=? WHERE id=?",
                   (paiement_id, f["id"]))
    db.commit()
    flash(f"Paiement {reference} enregistré : {len(factures)} facture(s) réglée(s).", "success")
    return redirect(url_for("paiement_detail", p_id=paiement_id))


@app.route("/paiements/<int:p_id>")
def paiement_detail(p_id):
    p = paiement_full(p_id)
    if p is None:
        abort(404)
    return render_template("paiement_detail.html", p=p, fmt=fmt_dinars,
                           op_libelle=libelle_operation(p["code_operation"]))


@app.route("/paiements/<int:p_id>/annuler", methods=["POST"])
def paiement_annuler(p_id):
    refus = exiger_droit("paiements", PERM_SUP)
    if refus:
        return refus
    p = query("SELECT * FROM paiement WHERE id=?", (p_id,), one=True)
    if p is None:
        abort(404)
    if p["declaration_etat"] == "declare":
        flash("Paiement déjà déclaré : annulez-le via une déclaration rectificative.", "error")
        return redirect(url_for("paiement_detail", p_id=p_id))
    db = get_db()
    db.execute("UPDATE facture SET statut='en_instance', paiement_id=NULL WHERE paiement_id=?", (p_id,))
    db.execute("DELETE FROM paiement WHERE id=?", (p_id,))
    db.commit()
    flash("Paiement annulé : les factures sont de nouveau en instance.", "success")
    return redirect(url_for("paiement_list"))

# ---------------------------------------------------------------------------
# Routes : déclaration RS
# ---------------------------------------------------------------------------

@app.route("/declaration", methods=["GET", "POST"])
def declaration():
    declarants = query("SELECT * FROM declarant ORDER BY raison_sociale")
    ctx = {
        "declarants": declarants,
        "paiements": [],
        "annulables": [],
        "annee": date.today().year,
        "mois": f"{date.today().month:02d}",
        "acte_depot": "0",
        "declarant_id": None,
    }
    if request.method == "POST" and request.form.get("action") == "preview":
        annee = request.form["annee_depot"]
        mois = request.form["mois_depot"]
        ctx.update(annee=annee, mois=mois, acte_depot=request.form["acte_depot"],
                   declarant_id=request.form.get("declarant_id"))
        if not REGEX_ANNEE.match(annee):
            flash("Année de dépôt invalide (20XX).", "error")
        elif not declarants:
            flash("Créez d'abord un déclarant.", "error")
        else:
            decl_id = request.form.get("declarant_id")
            mois_sql = f"{annee}-{mois}"
            if decl_id:
                base = ("SELECT id FROM paiement WHERE declarant_id = ? "
                        "AND strftime('%Y-%m', date_paiement) = ? ")
                params = [decl_id, mois_sql]
            else:
                base = "SELECT id FROM paiement WHERE strftime('%Y-%m', date_paiement) = ? "
                params = [mois_sql]
            ctx["paiements"] = [paiement_full(p["id"]) for p in
                                query(base + "AND declaration_etat IS NULL ORDER BY id", params)]
            ctx["annulables"] = [paiement_full(p["id"]) for p in
                                 query(base + "AND declaration_etat='declare' ORDER BY id", params)]
    elif request.method == "POST" and request.form.get("action") == "generate":
        return generate_xml()
    return render_template("declaration.html", **ctx, fmt=fmt_dinars)


def generate_xml():
    refus = exiger_droit("declaration", PERM_ECR)
    if refus:
        return refus
    annee = request.form["annee_depot"]
    mois = request.form["mois_depot"]
    acte = request.form["acte_depot"]
    decl_id = request.form.get("declarant_id")
    declarant = query("SELECT * FROM declarant WHERE id=?", (decl_id,), one=True) if decl_id else None
    ids_ajout = [int(v) for v in request.form.getlist("ajouter")]
    ids_annul = [int(v) for v in request.form.getlist("annuler")]
    ajout = [paiement_full(i) for i in ids_ajout]
    annul = [dict(query("SELECT * FROM paiement WHERE id=?", (i,), one=True)) for i in ids_annul]
    annul = [p for p in annul if p]

    if not REGEX_ANNEE.match(annee):
        flash("Année de dépôt invalide (20XX).", "error")
        return redirect(url_for("declaration"))
    if declarant is None:
        flash("Sélectionnez un déclarant.", "error")
        return redirect(url_for("declaration"))
    if not ajout and not annul:
        flash("Sélectionnez au moins un paiement à ajouter ou à annuler.", "error")
        return redirect(url_for("declaration"))
    for p in ajout:
        if not p["factures"]:
            flash(f"Paiement {p['reference']} : aucune facture rattachée.", "error")
            return redirect(url_for("declaration"))

    xml = build_declaration_xml(declarant, annee, mois, acte, ajout, annul)

    db = get_db()
    for p in ajout:
        db.execute("UPDATE paiement SET declaration_etat='declare' WHERE id=?", (p["id"],))
    for p in annul:
        db.execute("UPDATE paiement SET declaration_etat='annule' WHERE id=?", (p["id"],))
    db.commit()

    filename = f"DeclarationsRS_{declarant['matricule_fiscal']}_{annee}{mois}_{acte}.xml"
    return Response(xml, mimetype="application/xml",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})

# ---------------------------------------------------------------------------
# Routes : codes opération
# ---------------------------------------------------------------------------

@app.route("/codes-operation")
def codes_operation_list():
    codes = query("SELECT * FROM code_operation ORDER BY code")
    return render_template("codes_operation.html", codes=codes, fmt=fmt_dinars)


@app.route("/codes-operation/<int:c_id>")
def codes_operation_detail(c_id):
    co = query("SELECT * FROM code_operation WHERE id=?", (c_id,), one=True)
    if co is None:
        abort(404)
    nb = query("SELECT COUNT(*) c FROM paiement WHERE code_operation=?", (co["code"],), one=True)["c"]
    return render_template("codes_operation_detail.html", co=co, nb_paiements=nb, fmt=fmt_dinars)


def codes_operation_form(edit):
    refus = exiger_droit("codes_operation", PERM_ECR)
    if refus:
        return refus
    if request.method == "POST":
        data = {
            "code": request.form["code"].strip().upper(),
            "libelle": request.form["libelle"].strip(),
            "taux": request.form["taux"].strip().replace(",", "."),
            "choix": 1 if request.form.get("choix") else 0,
        }
        errors = []
        taux = None
        if not data["code"]:
            errors.append("Code obligatoire.")
        if not data["libelle"]:
            errors.append("Libellé obligatoire.")
        try:
            taux = float(data["taux"])
            if not (0 <= taux <= 100):
                raise ValueError
        except ValueError:
            errors.append("Taux : pourcentage entre 0 et 100.")
        if errors:
            for err in errors:
                flash(err, "error")
            merged = dict(edit) if edit else {}
            merged.update(data)
            return render_template("codes_operation_form.html", edit=merged)
        db = get_db()
        try:
            if edit:
                db.execute("UPDATE code_operation SET code=?, libelle=?, taux=?, choix=? WHERE id=?",
                           (data["code"], data["libelle"], taux, data["choix"], edit["id"]))
                flash("Code opération mis à jour.", "success")
            else:
                db.execute("INSERT INTO code_operation (code, libelle, taux, choix) VALUES (?,?,?,?)",
                           (data["code"], data["libelle"], taux, data["choix"]))
                flash("Code opération ajouté.", "success")
            db.commit()
        except sqlite3.IntegrityError:
            flash("Ce code existe déjà.", "error")
    return redirect(url_for("codes_operation_list"))


@app.route("/codes-operation/new", methods=["GET", "POST"])
def codes_operation_new():
    return codes_operation_form(None)


@app.route("/codes-operation/<int:c_id>/edit", methods=["GET", "POST"])
def codes_operation_edit(c_id):
    edit = query("SELECT * FROM code_operation WHERE id=?", (c_id,), one=True)
    if edit is None:
        abort(404)
    return codes_operation_form(dict(edit))


@app.route("/codes-operation/<int:c_id>/choix", methods=["POST"])
def codes_operation_choix(c_id):
    refus = exiger_droit("codes_operation", PERM_ECR)
    if refus:
        return refus
    co = query("SELECT * FROM code_operation WHERE id=?", (c_id,), one=True)
    if co is None:
        abort(404)
    db = get_db()
    db.execute("UPDATE code_operation SET choix=? WHERE id=?",
               (1 if request.form.get("choix") else 0, c_id))
    db.commit()
    return redirect(url_for("codes_operation_list"))


@app.route("/codes-operation/<int:c_id>/delete", methods=["POST"])
def codes_operation_delete(c_id):
    refus = exiger_droit("codes_operation", PERM_SUP)
    if refus:
        return refus
    co = query("SELECT * FROM code_operation WHERE id=?", (c_id,), one=True)
    if co is None:
        abort(404)
    db = get_db()
    db.execute("DELETE FROM code_operation WHERE id=?", (c_id,))
    db.commit()
    flash(f"Code opération {co['code']} supprimé.", "success")
    return redirect(url_for("codes_operation_list"))


# ---------------------------------------------------------------------------
# Authentification
# ---------------------------------------------------------------------------

REGEX_BACKUP_NAME = re.compile(r"^[A-Za-z0-9._-]+\.db$")
TABLES_REQUISES = {"users", "declarant", "beneficiaire", "facture", "ligne_facture", "paiement"}


def droits_utilisateur(u):
    if u["is_admin"]:
        return {m: PERM_LEC + PERM_ECR + PERM_SUP for m, _ in DROITS_MODULES}
    modules_valides = {m for m, _ in DROITS_MODULES}
    droits = {}
    for entree in (u["droits"] or "").split(","):
        entree = entree.strip()
        if not entree:
            continue
        if ":" in entree:
            m, perms = entree.split(":", 1)
            perms = "".join(p for p in perms if p in PERM_LIBELLES)
        else:
            m, perms = entree, PERM_LEC + PERM_ECR + PERM_SUP
        if m in modules_valides and perms:
            droits[m] = perms
    return droits


def droits_formulaire():
    parts = []
    for m, _ in DROITS_MODULES:
        perms = "".join(p for p in (PERM_LEC, PERM_ECR, PERM_SUP)
                        if request.form.get(f"droits_{m}_{p}"))
        if perms:
            parts.append(f"{m}:{perms}")
    return parts


def exiger_droit(module, perm):
    if perm in session.get("droits_map", {}).get(module, ""):
        return None
    libelle = PERM_LIBELLES[perm]
    article = "d'" if libelle[0] in "aeéèêiou" else "de "
    flash(f"Accès refusé : droit {article}{libelle} manquant pour ce module.", "error")
    return redirect(url_for("dashboard"))


@app.context_processor
def injecter_droits():
    return {"droits_map": session.get("droits_map", {})}


@app.before_request
def exiger_connexion():
    if request.endpoint in (None, "static", "login"):
        return None
    if "user_id" not in session:
        return redirect(url_for("login", next=request.path))
    u = query("SELECT * FROM users WHERE id=?", (session["user_id"],), one=True)
    if u is None:
        session.clear()
        return redirect(url_for("login"))
    droits = droits_utilisateur(u)
    session["is_admin"] = bool(u["is_admin"])
    session["droits_list"] = sorted(m for m, p in droits.items() if PERM_LEC in p)
    session["droits_map"] = droits
    module = next((m for pref, m in MODULE_PAR_PREFIXE
                   if request.endpoint.startswith(pref)), None)
    if module and module != "administration" and PERM_LEC not in droits.get(module, ""):
        if module == "dashboard":
            premier = next((m for m, _ in DROITS_MODULES
                            if PERM_LEC in droits.get(m, "")), None)
            if premier:
                return redirect(url_for(ENDPOINT_PAR_MODULE[premier]))
            session.clear()
            flash("Aucun droit d'accès n'a été attribué à votre compte.", "error")
            return redirect(url_for("login"))
        flash("Accès refusé : droit manquant pour ce module.", "error")
        return redirect(url_for("dashboard"))
    if module == "administration" and not u["is_admin"]:
        flash("Accès réservé aux administrateurs.", "error")
        return redirect(url_for("dashboard"))
    return None


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = query("SELECT * FROM users WHERE username=?",
                  (request.form["username"].strip().lower(),), one=True)
        if u and check_password_hash(u["password_hash"], request.form["password"]):
            session["user_id"] = u["id"]
            session["username"] = u["username"]
            session["is_admin"] = bool(u["is_admin"])
            dest = request.args.get("next") or url_for("dashboard")
            if not dest.startswith("/") or dest.startswith("//"):
                dest = url_for("dashboard")
            return redirect(dest)
        flash("Identifiant ou mot de passe incorrect.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/profil/motdepasse", methods=["GET", "POST"])
def profil_motdepasse():
    u = query("SELECT * FROM users WHERE id=?", (session["user_id"],), one=True)
    if request.method == "POST":
        actuel = request.form["actuel"]
        nouveau = request.form["nouveau"]
        confirmation = request.form["confirmation"]
        if not check_password_hash(u["password_hash"], actuel):
            flash("Mot de passe actuel incorrect.", "error")
        elif len(nouveau) < 6:
            flash("Mot de passe : 6 caractères minimum.", "error")
        elif nouveau != confirmation:
            flash("La confirmation ne correspond pas au nouveau mot de passe.", "error")
        elif check_password_hash(u["password_hash"], nouveau):
            flash("Le nouveau mot de passe doit être différent de l'actuel.", "error")
        else:
            db = get_db()
            db.execute("UPDATE users SET password_hash=? WHERE id=?",
                       (generate_password_hash(nouveau), u["id"]))
            db.commit()
            flash("Mot de passe mis à jour.", "success")
            return redirect(url_for("profil_motdepasse"))
    return render_template("profil_motdepasse.html")


def valider_base_sqlite(path):
    try:
        with open(path, "rb") as f:
            if f.read(16) != b"SQLite format 3\x00":
                return False
        conn = sqlite3.connect(path)
        integrite = conn.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        return integrite == "ok" and TABLES_REQUISES <= tables
    except sqlite3.Error:
        return False


def remplacer_base(source):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    horodatage = datetime.now().strftime("%Y%m%d%H%M%S")
    copie_avant = os.path.join(BACKUP_DIR, f"pre-restauration-{horodatage}.db")
    shutil.copy2(DB_PATH, copie_avant)
    shutil.copy2(source, DB_PATH)


# ---------------------------------------------------------------------------
# Administration
# ---------------------------------------------------------------------------

@app.route("/administration")
def administration():
    return redirect(url_for("administration_utilisateurs"))


@app.route("/administration/utilisateurs")
def administration_utilisateurs():
    users = query("SELECT * FROM users ORDER BY username")
    droits_par_user = {u["id"]: droits_utilisateur(u) for u in users}
    return render_template("utilisateurs.html", users=users,
                           droits_par_user=droits_par_user, modules=DROITS_MODULES,
                           perm_libelles=PERM_LIBELLES, fmt=fmt_dinars)


@app.route("/administration/sauvegarde")
def administration_sauvegarde():
    sauvegardes = []
    if os.path.isdir(BACKUP_DIR):
        for nom in sorted(os.listdir(BACKUP_DIR), reverse=True):
            chemin = os.path.join(BACKUP_DIR, nom)
            if os.path.isfile(chemin) and REGEX_BACKUP_NAME.match(nom):
                sauvegardes.append({
                    "nom": nom,
                    "taille": os.path.getsize(chemin),
                    "date": datetime.fromtimestamp(os.path.getmtime(chemin)),
                })
    return render_template("sauvegarde.html", sauvegardes=sauvegardes, fmt=fmt_dinars)


@app.route("/administration/utilisateurs/ajouter", methods=["POST"])
def utilisateur_ajouter():
    username = request.form["username"].strip().lower()
    motdepasse = request.form["password"]
    if len(username) < 3:
        flash("Identifiant : 3 caractères minimum.", "error")
    elif len(motdepasse) < 6:
        flash("Mot de passe : 6 caractères minimum.", "error")
    else:
        droits = droits_formulaire()
        if not droits:
            flash("Sélectionnez au moins un module avec un droit de lecture.", "error")
            return redirect(url_for("administration_utilisateurs"))
        db = get_db()
        try:
            db.execute("INSERT INTO users (username, password_hash, is_admin, droits) VALUES (?,?,?,?)",
                       (username, generate_password_hash(motdepasse),
                        1 if request.form.get("is_admin") else 0, ",".join(droits)))
            db.commit()
            flash(f"Utilisateur {username} créé.", "success")
        except sqlite3.IntegrityError:
            flash("Cet identifiant existe déjà.", "error")
    return redirect(url_for("administration_utilisateurs"))


@app.route("/administration/utilisateurs/<int:u_id>/motdepasse", methods=["POST"])
def utilisateur_motdepasse(u_id):
    motdepasse = request.form["password"]
    if len(motdepasse) < 6:
        flash("Mot de passe : 6 caractères minimum.", "error")
        return redirect(url_for("administration_utilisateurs"))
    db = get_db()
    db.execute("UPDATE users SET password_hash=? WHERE id=?",
               (generate_password_hash(motdepasse), u_id))
    db.commit()
    flash("Mot de passe mis à jour.", "success")
    return redirect(url_for("administration_utilisateurs"))


@app.route("/administration/utilisateurs/<int:u_id>/supprimer", methods=["POST"])
def utilisateur_supprimer(u_id):
    if u_id == session.get("user_id"):
        flash("Impossible de supprimer votre propre compte.", "error")
        return redirect(url_for("administration_utilisateurs"))
    u = query("SELECT * FROM users WHERE id=?", (u_id,), one=True)
    if u is None:
        abort(404)
    admins = query("SELECT COUNT(*) c FROM users WHERE is_admin=1 AND id!=?", (u_id,), one=True)["c"]
    if u["is_admin"] and admins == 0:
        flash("Impossible de supprimer le dernier administrateur.", "error")
        return redirect(url_for("administration_utilisateurs"))
    db = get_db()
    db.execute("DELETE FROM users WHERE id=?", (u_id,))
    db.commit()
    flash(f"Utilisateur {u['username']} supprimé.", "success")
    return redirect(url_for("administration_utilisateurs"))


@app.route("/administration/utilisateurs/<int:u_id>/droits", methods=["GET", "POST"])
def utilisateur_droits(u_id):
    u = query("SELECT * FROM users WHERE id=?", (u_id,), one=True)
    if u is None:
        abort(404)
    if request.method == "POST":
        droits = droits_formulaire()
        if not droits:
            flash("Sélectionnez au moins un module avec un droit de lecture.", "error")
            return redirect(url_for("utilisateur_droits", u_id=u_id))
        db = get_db()
        db.execute("UPDATE users SET droits=? WHERE id=?", (",".join(droits), u_id))
        db.commit()
        flash(f"Droits de {u['username']} mis à jour.", "success")
        return redirect(url_for("administration_utilisateurs"))
    return render_template("utilisateur_droits.html", u=u, modules=DROITS_MODULES,
                           droits_u=droits_utilisateur(u),
                           perm_libelles=PERM_LIBELLES)


@app.route("/administration/sauvegarder", methods=["POST"])
def sauvegarder():
    refus = exiger_droit("sauvegarde", PERM_ECR)
    if refus:
        return refus
    os.makedirs(BACKUP_DIR, exist_ok=True)
    nom = f"sauvegarde-{datetime.now().strftime('%Y%m%d%H%M%S')}.db"
    shutil.copy2(DB_PATH, os.path.join(BACKUP_DIR, nom))
    flash(f"Sauvegarde créée : {nom}.", "success")
    return redirect(url_for("administration_sauvegarde"))


@app.route("/administration/sauvegardes/<nom>/telecharger")
def sauvegarde_telecharger(nom):
    refus = exiger_droit("sauvegarde", PERM_LEC)
    if refus:
        return refus
    if not REGEX_BACKUP_NAME.match(nom):
        abort(404)
    chemin = os.path.join(BACKUP_DIR, nom)
    if not os.path.isfile(chemin):
        abort(404)
    return send_file(chemin, as_attachment=True, download_name=nom)


@app.route("/administration/sauvegardes/<nom>/restaurer", methods=["POST"])
def sauvegarde_restaurer(nom):
    refus = exiger_droit("sauvegarde", PERM_ECR)
    if refus:
        return refus
    if not REGEX_BACKUP_NAME.match(nom):
        abort(404)
    chemin = os.path.join(BACKUP_DIR, nom)
    if not os.path.isfile(chemin) or not valider_base_sqlite(chemin):
        flash("Sauvegarde invalide : restauration refusée.", "error")
        return redirect(url_for("administration_sauvegarde"))
    remplacer_base(chemin)
    flash(f"Base restaurée depuis {nom} (l'état précédent a été sauvegardé).", "success")
    return redirect(url_for("administration_sauvegarde"))


@app.route("/administration/sauvegardes/<nom>/supprimer", methods=["POST"])
def sauvegarde_supprimer(nom):
    refus = exiger_droit("sauvegarde", PERM_SUP)
    if refus:
        return refus
    if not REGEX_BACKUP_NAME.match(nom):
        abort(404)
    chemin = os.path.join(BACKUP_DIR, nom)
    if os.path.isfile(chemin):
        os.remove(chemin)
        flash(f"Sauvegarde {nom} supprimée.", "success")
    return redirect(url_for("administration_sauvegarde"))


@app.route("/administration/restaurer-upload", methods=["POST"])
def restaurer_upload():
    refus = exiger_droit("sauvegarde", PERM_ECR)
    if refus:
        return refus
    fichier = request.files.get("fichier")
    if not fichier or not fichier.filename:
        flash("Sélectionnez un fichier de base (.db).", "error")
        return redirect(url_for("administration_sauvegarde"))
    os.makedirs(BACKUP_DIR, exist_ok=True)
    temp = os.path.join(BACKUP_DIR, f"upload-{datetime.now().strftime('%Y%m%d%H%M%S')}.db")
    fichier.save(temp)
    if not valider_base_sqlite(temp):
        os.remove(temp)
        flash("Fichier invalide : base SQLite attendue avec les tables de l'application.", "error")
        return redirect(url_for("administration_sauvegarde"))
    remplacer_base(temp)
    os.remove(temp)
    flash("Base restaurée depuis le fichier (l'état précédent a été sauvegardé).", "success")
    return redirect(url_for("administration_sauvegarde"))


# ---------------------------------------------------------------------------
# Démarrage
# ---------------------------------------------------------------------------

init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)

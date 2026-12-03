"""Application web de gestion et de télédéclaration des retenues à la source (Tunisie).

Tables : declarant, beneficiaire, facture, ligne_facture.
Génère le fichier XML DeclarationsRS conforme aux schémas officiels :
  - TEJDeclarationRS_v1.0.xsd
  - TEJRSCodesOperations_v1.0.xsd
  - TEJISOPaysDevises.xsd
"""
import json
import math
import os
import re
import sqlite3
import xml.etree.ElementTree as ET
from datetime import date, datetime
from xml.sax.saxutils import escape

from flask import (Flask, Response, abort, flash, g, redirect, render_template,
                   request, url_for)

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "rs.db")
DATA_DIR = os.path.join(BASE, "data")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "rs-app-dev-secret")

# ---------------------------------------------------------------------------
# Données de référence
# ---------------------------------------------------------------------------

def _load(name):
    with open(os.path.join(DATA_DIR, name), encoding="utf-8") as f:
        return json.load(f)


CODES_OPERATIONS = _load("codes_operations.json")
PAYS = _load("pays.json")
DEVISES = _load("devises.json")
OPS_BY_CODE = {o["code"]: o for o in CODES_OPERATIONS}
PAYS_BY_CODE = {p["code"]: p["libelle"] for p in PAYS}
DEVISES_BY_CODE = {d["code"]: d["libelle"] for d in DEVISES}
TAUX_TVA = [7.0, 13.0, 19.0]

REGEX_MF = re.compile(r"^\d{7}[A-Z]$")
REGEX_CIN = re.compile(r"^\d{8}$")
REGEX_EMAIL = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")
REGEX_ANNEE = re.compile(r"^20\d{2}$")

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
CREATE TABLE IF NOT EXISTS facture (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    declarant_id INTEGER NOT NULL REFERENCES declarant(id),
    beneficiaire_id INTEGER NOT NULL REFERENCES beneficiaire(id),
    reference TEXT NOT NULL,
    date_paiement TEXT NOT NULL,
    devise_code TEXT,
    taux_change REAL,
    statut TEXT NOT NULL DEFAULT 'brouillon' CHECK (statut IN ('brouillon','declare','annule')),
    UNIQUE (declarant_id, reference)
);
CREATE TABLE IF NOT EXISTS ligne_facture (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facture_id INTEGER NOT NULL REFERENCES facture(id) ON DELETE CASCADE,
    annee_facturation TEXT NOT NULL,
    code_operation TEXT NOT NULL,
    cnpc INTEGER NOT NULL DEFAULT 0 CHECK (cnpc IN (0,1)),
    p_charge INTEGER NOT NULL DEFAULT 0 CHECK (p_charge IN (0,1)),
    montant_ht INTEGER NOT NULL,
    taux_tva REAL,
    taux_rs REAL NOT NULL,
    base_rs TEXT NOT NULL DEFAULT 'HT' CHECK (base_rs IN ('HT','TTC')),
    taxe_code TEXT,
    taxe_taux REAL,
    montant_tva INTEGER NOT NULL DEFAULT 0,
    montant_ttc INTEGER NOT NULL DEFAULT 0,
    montant_rs INTEGER NOT NULL DEFAULT 0,
    montant_net_servi INTEGER NOT NULL DEFAULT 0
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
    db.executescript(SCHEMA)
    db.commit()
    db.close()


# ---------------------------------------------------------------------------
# Moteur de calcul RS (montants en millimes, arrondi arithmétique)
# ---------------------------------------------------------------------------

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


@app.template_filter("date_fr")
def date_fr(value):
    """Convertit une date stockée JJ/MM/AAAA vers AAAA-MM-JJ pour <input type=date>."""
    try:
        return datetime.strptime(value, "%d/%m/%Y").strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return ""


def fmt_dinars(millimes):
    if millimes is None:
        return ""
    sign = "-" if millimes < 0 else ""
    m = abs(int(millimes))
    return f"{sign}{m // 1000:,}.{m % 1000:03d}".replace(",", " ")


def compute_ligne(data):
    """Calcule TVA, TTC, RS et net servi (millimes) pour une ligne de facture."""
    ht = int(data["montant_ht"])
    taux_tva = data.get("taux_tva")
    taux_rs = float(data["taux_rs"])
    montant_tva = round_millimes(ht * float(taux_tva) / 100.0) if taux_tva else 0
    montant_ttc = ht + montant_tva
    base = ht if data.get("base_rs", "HT") == "HT" else montant_ttc
    montant_rs = round_millimes(base * taux_rs / 100.0)
    return {
        "montant_tva": montant_tva,
        "montant_ttc": montant_ttc,
        "montant_rs": montant_rs,
        "montant_net_servi": montant_ttc - montant_rs,
    }


def facture_totals(lignes):
    lignes = [dict(l) for l in lignes]
    tot = {"ht": 0, "tva": 0, "ttc": 0, "rs": 0, "net": 0, "taxes": {}}
    for l in lignes:
        tot["ht"] += l["montant_ht"]
        tot["tva"] += l["montant_tva"]
        tot["ttc"] += l["montant_ttc"]
        tot["rs"] += l["montant_rs"]
        tot["net"] += l["montant_net_servi"]
        if l.get("taxe_code") and l.get("taxe_taux"):
            montant_taxe = round_millimes(l["montant_ht"] * float(l["taxe_taux"]) / 100.0)
            t = tot["taxes"].setdefault(l["taxe_code"], {"montant": 0, "taux": l["taxe_taux"]})
            t["montant"] += montant_taxe
    return tot


def devise_amounts(millimes, taux_change):
    value = millimes / 1000.0 / taux_change
    return round_millimes(value * 1000) / 1000.0

# ---------------------------------------------------------------------------
# Validation (règles issues des XSD)
# ---------------------------------------------------------------------------

def validate_ligne(l):
    errors = []
    if not REGEX_ANNEE.match(l["annee_facturation"] or ""):
        errors.append("Année de facturation invalide (format 20XX).")
    if l["code_operation"] not in OPS_BY_CODE:
        errors.append("Code opération inconnu.")
    if l["montant_ht"] is None or l["montant_ht"] < 0:
        errors.append("Montant HT invalide.")
    taux_rs = l.get("taux_rs")
    if taux_rs is None or not (0 <= float(taux_rs) <= 100):
        errors.append("Taux RS invalide (0 à 100).")
    taux_tva = l.get("taux_tva")
    if taux_tva and float(taux_tva) not in TAUX_TVA:
        errors.append("Taux TVA doit valoir 7, 13 ou 19.")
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


def build_operation_xml(parent, l, devise_code=None, taux_change=None):
    l = dict(l)
    op = _el(parent, "Operation", IdTypeOperation=l["code_operation"])
    _el(op, "AnneeFacturation", l["annee_facturation"])
    _el(op, "CNPC", l["cnpc"])
    _el(op, "P_Charge", l["p_charge"])
    _el(op, "MontantHT", l["montant_ht"])
    _el(op, "TauxRS", f"{float(l['taux_rs']):.2f}")
    if l["taux_tva"]:
        _el(op, "TauxTVA", f"{float(l['taux_tva']):.2f}")
        _el(op, "MontantTVA", l["montant_tva"])
    _el(op, "MontantTTC", l["montant_ttc"])
    _el(op, "MontantRS", l["montant_rs"])
    if l.get("taxe_code") and l.get("taxe_taux"):
        montant_taxe = round_millimes(l["montant_ht"] * float(l["taxe_taux"]) / 100.0)
        _el(op, "TaxeAdditionnelle", montant_taxe, Code=l["taxe_code"], Taux=f"{float(l['taxe_taux']):.2f}")
    _el(op, "MontantNetServi", l["montant_net_servi"])
    if devise_code and taux_change:
        dev = _el(op, "Devise")
        _el(dev, "CodeDevise", devise_code)
        _el(dev, "TauxChange", f"{taux_change}")
        _el(dev, "MontantRSDevise", f"{devise_amounts(l['montant_rs'], taux_change):.3f}")
        _el(dev, "MontantTTCDevise", f"{devise_amounts(l['montant_ttc'], taux_change):.3f}")
        _el(dev, "MontantNetServiDevise", f"{devise_amounts(l['montant_net_servi'], taux_change):.3f}")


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
                          factures_ajout, factures_annul):
    root = _el(None, "DeclarationsRS", VersionSchema="1.0")

    dec = _el(root, "Declarant")
    _el(dec, "TypeIdentifiant", 1)
    _el(dec, "Identifiant", declarant["matricule_fiscal"].upper())
    _el(dec, "CategorieContribuable", declarant["categorie"])

    ref = _el(root, "ReferenceDeclaration")
    _el(ref, "ActeDepot", acte_depot)
    _el(ref, "AnneeDepot", annee)
    _el(ref, "MoisDepot", mois)

    if factures_ajout:
        ajouter = _el(root, "AjouterCertificats")
        for fac in factures_ajout:
            lignes = facture_lignes(fac["id"])
            tot = facture_totals(lignes)
            certif = _el(ajouter, "Certificat")
            build_taxpayer_xml(certif, "Beneficiaire", get_beneficiaire(fac["beneficiaire_id"]))
            _el(certif, "DatePayement", datetime.strptime(fac["date_paiement"], "%Y-%m-%d").strftime("%d/%m/%Y"))
            _el(certif, "Ref_certif_chez_declarant", fac["reference"])
            liste = _el(certif, "ListeOperations")
            for l in lignes:
                build_operation_xml(liste, l, fac["devise_code"], fac["taux_change"])
            total = _el(certif, "TotalPayement")
            _el(total, "TotalMontantHT", tot["ht"])
            _el(total, "TotalMontantTVA", tot["tva"])
            _el(total, "TotalMontantTTC", tot["ttc"])
            _el(total, "TotalMontantRS", tot["rs"])
            if tot["taxes"]:
                taxes = _el(total, "TotalTaxes")
                for code, t in tot["taxes"].items():
                    _el(taxes, "TotalTaxeAdditionnelle", Code=code, Montant=t["montant"])
            _el(total, "TotalMontantNetServi", tot["net"])
            if fac["devise_code"] and fac["taux_change"]:
                tot_dev = _el(total, "TotalDevise")
                el_dev = _el(tot_dev, "TotalMontantDevise", Code=fac["devise_code"])
                _el(el_dev, "TotalMontantRS", f"{devise_amounts(tot['rs'], fac['taux_change']):.3f}")
                _el(el_dev, "TotalMontantTTC", f"{devise_amounts(tot['ttc'], fac['taux_change']):.3f}")
                _el(el_dev, "TotalMontantNetServi", f"{devise_amounts(tot['net'], fac['taux_change']):.3f}")

    if factures_annul:
        annuler = _el(root, "AnnulerCertificats")
        for fac in factures_annul:
            c = _el(annuler, "Certificat")
            _el(c, "Ref_certif_chez_declarant", fac["reference"])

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
    fac = query("SELECT * FROM facture WHERE id = ?", (f_id,), one=True)
    if fac is None:
        return None
    lignes = facture_lignes(f_id)
    fac = dict(fac)
    fac["lignes"] = [dict(l) for l in lignes]
    fac["totaux"] = facture_totals(fac["lignes"])
    return fac

# ---------------------------------------------------------------------------
# Routes : tableau de bord
# ---------------------------------------------------------------------------

@app.route("/")
def dashboard():
    stats = {
        "declarants": query("SELECT COUNT(*) c FROM declarant", one=True)["c"],
        "beneficiaires": query("SELECT COUNT(*) c FROM beneficiaire", one=True)["c"],
        "factures": query("SELECT COUNT(*) c FROM facture", one=True)["c"],
        "rs_mois": query(
            "SELECT COALESCE(SUM(montant_rs),0) s FROM ligne_facture l "
            "JOIN facture f ON f.id = l.facture_id "
            "WHERE strftime('%Y-%m', f.date_paiement) = strftime('%Y-%m','now')", one=True)["s"],
    }
    dernieres = query(
        "SELECT f.*, b.nom AS beneficiaire, d.raison_sociale AS declarant, "
        "(SELECT COALESCE(SUM(montant_rs),0) FROM ligne_facture WHERE facture_id = f.id) AS total_rs "
        "FROM facture f "
        "JOIN beneficiaire b ON b.id = f.beneficiaire_id "
        "JOIN declarant d ON d.id = f.declarant_id "
        "ORDER BY f.id DESC LIMIT 8")
    return render_template("dashboard.html", stats=stats, dernieres=dernieres,
                           fmt=fmt_dinars, statut_badge=STATUT_BADGE)


STATUT_BADGE = {"brouillon": "badge-warn", "declare": "badge-ok", "annule": "badge-err"}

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
# Routes : bénéficiaires
# ---------------------------------------------------------------------------

@app.route("/beneficiaires")
def beneficiaire_list():
    benefs = query("SELECT * FROM beneficiaire ORDER BY nom")
    edit = None
    if request.args.get("edit"):
        edit = query("SELECT * FROM beneficiaire WHERE id = ?", (request.args["edit"],), one=True)
    return render_template("beneficiaires.html", benefs=benefs, edit=edit,
                           pays=PAYS, type_labels=TYPE_IDENTIFIANT_LABELS)


TYPE_IDENTIFIANT_LABELS = {
    1: "Matricule fiscal", 2: "CIN", 3: "Passeport", 4: "Carte de séjour", 5: "Autre identifiant fiscal",
}


@app.route("/beneficiaires/save", methods=["POST"])
def beneficiaire_save():
    data = {
        "type_identifiant": int(request.form["type_identifiant"]),
        "identifiant": request.form["identifiant"].strip().upper(),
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
        return redirect(url_for("beneficiaire_list"))
    db = get_db()
    vals = (data["type_identifiant"], data["identifiant"], data["date_naissance"], data["pays"],
            data["resident"], data["categorie"], data["nom"], data["adresse"], data["activite"],
            data["email"], data["telephone"])
    if request.form.get("id"):
        db.execute("UPDATE beneficiaire SET type_identifiant=?, identifiant=?, date_naissance=?, pays=?, resident=?, "
                   "categorie=?, nom=?, adresse=?, activite=?, email=?, telephone=? WHERE id=?",
                   vals + (request.form["id"],))
        flash("Bénéficiaire mis à jour.", "success")
    else:
        db.execute("INSERT INTO beneficiaire (type_identifiant, identifiant, date_naissance, pays, resident, categorie, "
                   "nom, adresse, activite, email, telephone) VALUES (?,?,?,?,?,?,?,?,?,?,?)", vals)
        flash("Bénéficiaire ajouté.", "success")
    db.commit()
    return redirect(url_for("beneficiaire_list"))


@app.route("/beneficiaires/delete/<int:b_id>", methods=["POST"])
def beneficiaire_delete(b_id):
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
# Routes : factures et lignes de facture
# ---------------------------------------------------------------------------

@app.route("/factures")
def facture_list():
    factures = query(
        "SELECT f.*, b.nom AS beneficiaire, d.raison_sociale AS declarant, "
        "(SELECT COALESCE(SUM(montant_rs),0) FROM ligne_facture WHERE facture_id=f.id) AS total_rs, "
        "(SELECT COUNT(*) FROM ligne_facture WHERE facture_id=f.id) AS nb_lignes "
        "FROM facture f JOIN beneficiaire b ON b.id=f.beneficiaire_id "
        "JOIN declarant d ON d.id=f.declarant_id ORDER BY f.date_paiement DESC, f.id DESC")
    return render_template("factures.html", factures=factures, fmt=fmt_dinars,
                           statut_badge=STATUT_BADGE)


@app.route("/factures/new", methods=["GET", "POST"])
def facture_new():
    declarants = query("SELECT * FROM declarant ORDER BY raison_sociale")
    benefs = query("SELECT * FROM beneficiaire ORDER BY nom")
    if request.method == "POST":
        db = get_db()
        cur = db.execute(
            "INSERT INTO facture (declarant_id, beneficiaire_id, reference, date_paiement, devise_code, taux_change) "
            "VALUES (?,?,?,?,?,?)",
            (request.form["declarant_id"], request.form["beneficiaire_id"],
             request.form["reference"].strip(), request.form["date_paiement"],
             request.form.get("devise_code") or None,
             float(request.form["taux_change"]) if request.form.get("taux_change") else None))
        db.commit()
        flash("Facture créée. Ajoutez les lignes d'opération.", "success")
        return redirect(url_for("facture_detail", f_id=cur.lastrowid))
    return render_template("facture_form.html", facture=None, declarants=declarants,
                           benefs=benefs, devises=DEVISES, today=date.today().isoformat())


@app.route("/factures/<int:f_id>")
def facture_detail(f_id):
    fac = facture_full(f_id)
    if fac is None:
        abort(404)
    benef = get_beneficiaire(fac["beneficiaire_id"])
    return render_template("facture_detail.html", fac=fac, benef=benef,
                           codes=CODES_OPERATIONS, taux_tva=TAUX_TVA,
                           fmt=fmt_dinars, today=date.today().isoformat(),
                           statut_badge=STATUT_BADGE,
                           type_label=TYPE_IDENTIFIANT_LABELS.get(benef["type_identifiant"]),
                           pays_label=PAYS_BY_CODE.get(benef["pays"], ""),
                           devise_label=DEVISES_BY_CODE.get(fac["devise_code"], "TND"))


@app.route("/factures/<int:f_id>/delete", methods=["POST"])
def facture_delete(f_id):
    db = get_db()
    db.execute("DELETE FROM ligne_facture WHERE facture_id=?", (f_id,))
    db.execute("DELETE FROM facture WHERE id=?", (f_id,))
    db.commit()
    flash("Facture supprimée.", "success")
    return redirect(url_for("facture_list"))


@app.route("/factures/<int:f_id>/lignes/add", methods=["POST"])
def ligne_add(f_id):
    if facture_full(f_id) is None:
        abort(404)
    data = {
        "annee_facturation": request.form["annee_facturation"].strip(),
        "code_operation": request.form["code_operation"],
        "cnpc": 1 if request.form.get("cnpc") else 0,
        "p_charge": 1 if request.form.get("p_charge") else 0,
        "montant_ht": parse_dinars(request.form["montant_ht"]),
        "taux_tva": request.form.get("taux_tva") or None,
        "taux_rs": request.form.get("taux_rs") or None,
        "base_rs": request.form.get("base_rs", "HT"),
        "taxe_code": (request.form.get("taxe_code") or "").strip() or None,
        "taxe_taux": request.form.get("taxe_taux") or None,
    }
    errors = validate_ligne(data)
    if data["taux_rs"] is None:
        errors.append("Taux RS obligatoire.")
    if errors:
        for err in errors:
            flash(err, "error")
        return redirect(url_for("facture_detail", f_id=f_id))
    data.update(compute_ligne(data))
    db = get_db()
    db.execute(
        "INSERT INTO ligne_facture (facture_id, annee_facturation, code_operation, cnpc, p_charge, montant_ht, "
        "taux_tva, taux_rs, base_rs, taxe_code, taxe_taux, montant_tva, montant_ttc, montant_rs, montant_net_servi) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (f_id, data["annee_facturation"], data["code_operation"], data["cnpc"], data["p_charge"],
         data["montant_ht"], data["taux_tva"], float(data["taux_rs"]), data["base_rs"],
         data["taxe_code"], data["taxe_taux"], data["montant_tva"], data["montant_ttc"],
         data["montant_rs"], data["montant_net_servi"]))
    db.commit()
    flash("Ligne ajoutée.", "success")
    return redirect(url_for("facture_detail", f_id=f_id))


@app.route("/lignes/<int:l_id>/delete", methods=["POST"])
def ligne_delete(l_id):
    ligne = query("SELECT * FROM ligne_facture WHERE id=?", (l_id,), one=True)
    if ligne is None:
        abort(404)
    db = get_db()
    db.execute("DELETE FROM ligne_facture WHERE id=?", (l_id,))
    db.commit()
    flash("Ligne supprimée.", "success")
    return redirect(url_for("facture_detail", f_id=ligne["facture_id"]))

# ---------------------------------------------------------------------------
# Routes : déclaration RS
# ---------------------------------------------------------------------------

@app.route("/declaration", methods=["GET", "POST"])
def declaration():
    declarants = query("SELECT * FROM declarant ORDER BY raison_sociale")
    ctx = {
        "declarants": declarants,
        "factures": [],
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
            sql = ("SELECT f.*, b.nom AS beneficiaire FROM facture f "
                   "JOIN beneficiaire b ON b.id=f.beneficiaire_id "
                   "WHERE f.declarant_id = ? AND strftime('%Y-%m', f.date_paiement) = ? AND f.statut != 'annule'")
            params = [decl_id, f"{annee}-{mois}"] if decl_id else [f"{annee}-{mois}"]
            if not decl_id:
                sql = sql.replace("f.declarant_id = ? AND ", "")
            ctx["factures"] = [dict(f) for f in query(sql, params)]
            annul_sql = sql + " AND f.statut = 'declare'"
            ctx["annulables"] = [dict(f) for f in query(annul_sql, params)]
    elif request.method == "POST" and request.form.get("action") == "generate":
        return generate_xml()
    return render_template("declaration.html", **ctx,
                           facture_full=facture_full, fmt=fmt_dinars)


def collect_declaration_params(form):
    annee = form["annee_depot"]
    mois = form["mois_depot"]
    acte = form["acte_depot"]
    decl_id = form.get("declarant_id")
    declarant = query("SELECT * FROM declarant WHERE id=?", (decl_id,), one=True) if decl_id else None
    ids_ajout = [int(v) for v in form.getlist("ajouter")]
    ids_annul = [int(v) for v in form.getlist("annuler")]
    factures_ajout = [query("SELECT * FROM facture WHERE id=?", (i,), one=True) for i in ids_ajout]
    factures_annul = [query("SELECT * FROM facture WHERE id=?", (i,), one=True) for i in ids_annul]
    return annee, mois, acte, declarant, [f for f in factures_ajout if f], [f for f in factures_annul if f]


def generate_xml():
    annee, mois, acte, declarant, ajout, annul = collect_declaration_params(request.form)
    if not REGEX_ANNEE.match(annee):
        flash("Année de dépôt invalide (20XX).", "error")
        return redirect(url_for("declaration"))
    if declarant is None:
        flash("Sélectionnez un déclarant.", "error")
        return redirect(url_for("declaration"))
    if not ajout and not annul:
        flash("Sélectionnez au moins un certificat à ajouter ou à annuler.", "error")
        return redirect(url_for("declaration"))

    for fac in ajout:
        if not facture_lignes(fac["id"]):
            flash(f"Facture {fac['reference']} : aucune ligne d'opération.", "error")
            return redirect(url_for("declaration"))

    xml = build_declaration_xml(declarant, annee, mois, acte, ajout, annul)

    db = get_db()
    for fac in ajout:
        db.execute("UPDATE facture SET statut='declare' WHERE id=?", (fac["id"],))
    for fac in annul:
        db.execute("UPDATE facture SET statut='annule' WHERE id=?", (fac["id"],))
    db.commit()

    filename = f"DeclarationsRS_{declarant['matricule_fiscal']}_{annee}{mois}_{acte}.xml"
    return Response(xml, mimetype="application/xml",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})

# ---------------------------------------------------------------------------
# Démarrage
# ---------------------------------------------------------------------------

init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)

"""Extrait les énumérations des schémas XSD officiels (TEJ) vers des fichiers JSON.

Usage :
    python3 scripts/extract_data.py <xsd_codes_operations> <xsd_pays_devises>

Génère :
    data/codes_operations.json  (codes RS + libellés + taux indicatifs)
    data/pays.json              (codes ISO 3166 alpha-2 + libellés)
    data/devises.json           (codes ISO 4217 + libellés)
"""
import json
import os
import re
import sys
import xml.etree.ElementTree as ET


def parse_lenient(path):
    """Parse un XSD en supprimant les balises de fermeture dupliquées
    (présentes par erreur dans le fichier source TEJISOPaysDevises)."""
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    text = re.sub(r"(</xs:enumeration>\s*)+</xs:enumeration>", r"</xs:enumeration>", text)
    return ET.fromstring(text)

NS = {"xs": "http://www.w3.org/2001/XMLSchema"}

TAUX_INDICATIFS = {
    "RS1_000001": 15, "RS1_000002": 15,
    "RS2_000001": 10, "RS2_000002": 15, "RS2_000003": 10,
    "RS2_000004": 15, "RS2_000005": 0,
    "RS3_000001": 10, "RS3_000002": 20, "RS3_000003": 20,
    "RS3_000004": 10, "RS3_000005": 20,
    "RS4_000001": 15, "RS4_000002": 15,
    "RS5_000001": 10, "RS5_000002": 20, "RS5_000003": 20,
    "RS6_000001": 2.5, "RS6_000002": 5, "RS6_000003": 5,
    "RS6_000004": 5, "RS6_000005": 5,
    "RS7_000001": 1, "RS7_000002": 1, "RS7_000003": 1,
    "RS7_000004": 1, "RS7_000005": 1, "RS7_000006": 0, "RS7_000007": 1,
    "RS8_000001": 10, "RS8_000002": 15, "RS8_000003": 15,
    "RS9_000001": 15, "RS9_000002": 15, "RS9_000003": 35,
    "RS9_000004": 15, "RS9_000005": 15, "RS9_000006": 15,
    "RS9_000007": 35, "RS9_000008": 35,
    "RS10_000001": 0, "RS10_000002": 15, "RS10_000003": 5,
    "RS10_000004": 10, "RS10_000005": 15, "RS10_000006": 1,
    "RS11_000001": 10,
}


def simple_types(root):
    return {st.get("name"): st for st in root.findall("xs:simpleType", NS)}


def enumerations(st):
    out = []
    for e in st.findall("xs:restriction/xs:enumeration", NS):
        doc_el = e.find("xs:annotation/xs:documentation", NS)
        doc = " ".join((doc_el.text or "").split()) if doc_el is not None else ""
        out.append({"code": e.get("value"), "libelle": doc})
    return out


def main():
    xsd_codes, xsd_iso = sys.argv[1], sys.argv[2]
    base = os.path.join(os.path.dirname(__file__), "..", "data")

    root_codes = parse_lenient(xsd_codes)
    st_ops = simple_types(root_codes)["TypeCodesOperations"]
    ops = []
    for item in enumerations(st_ops):
        code = item["code"]
        ops.append({
            "code": code,
            "libelle": item["libelle"],
            "taux_indicatif": TAUX_INDICATIFS.get(code, 0),
        })
    with open(os.path.join(base, "codes_operations.json"), "w", encoding="utf-8") as f:
        json.dump(ops, f, ensure_ascii=False, indent=2)

    root_iso = parse_lenient(xsd_iso)
    sts = simple_types(root_iso)
    with open(os.path.join(base, "pays.json"), "w", encoding="utf-8") as f:
        json.dump(enumerations(sts["TypeCodesPays"]), f, ensure_ascii=False, indent=2)
    with open(os.path.join(base, "devises.json"), "w", encoding="utf-8") as f:
        json.dump(enumerations(sts["TypeCodeDevise"]), f, ensure_ascii=False, indent=2)

    print(f"codes_operations: {len(ops)}")
    print(f"pays: {len(enumerations(sts['TypeCodesPays']))}")
    print(f"devises: {len(enumerations(sts['TypeCodeDevise']))}")


if __name__ == "__main__":
    main()

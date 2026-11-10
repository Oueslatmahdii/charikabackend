"""Demo organization with sample documents (Phase 16) — for demos and portfolio videos.

    python -m scripts.seed_demo            # create (or re-create with --reset)
    python -m scripts.seed_demo --reset    # delete the demo data first

Goes through the REAL API (http://127.0.0.1:8000), so uploads are validated,
stored, queued, extracted and embedded exactly like a user's. Needs the API,
the worker and Ollama running. Emails of the demo accounts are marked as
verified directly in the database (there is no inbox behind them).

Accounts (password for all three: Demo-Password-2026):
    owner     sana@atlas-demo.tn
    admin     karim@atlas-demo.tn
    employee  leila@atlas-demo.tn
"""

import argparse
import subprocess
import sys
import time
from pathlib import Path

import httpx

from app.core.config import settings
from tests.files import text_pdf

ROOT = Path(__file__).resolve().parent.parent
API = "http://127.0.0.1:8000/api/v1"
PASSWORD = "Demo-Password-2026"
DOMAIN = "atlas-demo.tn"
ORG_NAME = "Atlas Logistics (demo)"
PEOPLE = [
    ("owner", "sana", "Sana Ben Ali"),
    ("admin", "karim", "Karim Trabelsi"),
    ("employee", "leila", "Leila Mansour"),
]

HANDBOOK = """# Atlas Logistics — Employee Handbook

## Working hours
Office hours are 8:00 to 17:00, Monday to Friday, with a one-hour lunch break.
Warehouse teams work in two shifts: 6:00–14:00 and 14:00–22:00.

## Annual leave
Every employee is entitled to 30 days of paid annual leave per year.
Leave requests must be submitted at least 2 weeks in advance through the HR portal.
Up to 5 unused days can be carried over to the next year.

## Remote work
Office staff may work remotely up to 2 days per week, with their manager's approval.
Warehouse and driver roles are on-site only.

## Probation
New employees have a probation period of 3 months, renewable once.

## Sick leave
Notify your manager before 9:00 on the first day. A medical certificate is required
from the third consecutive day of absence.
"""

SECURITY = """# IT Security Policy

1. Passwords must be at least 12 characters long and unique to each service.
2. Multi-factor authentication (MFA) is mandatory for email and the ERP.
3. Lock your screen whenever you leave your desk.
4. Report any security incident (lost laptop, phishing email, suspicious login) to
   security@atlas-demo.tn within 24 hours.
5. Customer data must never be stored on personal devices or personal cloud accounts.
6. Laptops are encrypted and receive updates automatically every Tuesday.
"""

EXPENSES_FR = """Politique de remboursement des frais professionnels

Les notes de frais doivent être déposées dans un délai de 30 jours après la dépense,
avec les justificatifs originaux.

Plafonds :
- Repas d'affaires : 40 TND par personne.
- Hôtel en Tunisie : 180 TND par nuit (petit-déjeuner inclus).
- Indemnité kilométrique (véhicule personnel) : 0,5 TND par kilomètre.

Les billets d'avion sont réservés par le service achats, en classe économique.
Le remboursement est effectué avec le salaire du mois suivant.
"""

CONTRACT_PAGES = [
    "SUPPLY AGREEMENT\n\nBetween Atlas Logistics SARL (the Client)\nand MedTrans SARL (the Supplier)\n"
    "Signed in Tunis on 15 January 2026.\n\nArticle 1 - Purpose\nThe Supplier provides refrigerated transport\n"
    "for pharmaceutical products between Tunis, Sfax and Sousse.",
    "Article 2 - Prices and payment\nPrices are listed in Annex A and fixed for 12 months.\n"
    "Invoices are payable within 45 days of the invoice date by bank transfer.\n\n"
    "Article 3 - Delivery and penalties\nLate deliveries incur a penalty of 0.5% of the order value\n"
    "per day of delay, capped at 10% of the order value.\nTemperature must stay between 2 and 8 degrees C.",
    "Article 4 - Duration and termination\nThe agreement runs for 2 years and renews automatically.\n"
    "Either party may terminate with 60 days written notice.\n\nArticle 5 - Governing law\n"
    "This agreement is governed by Tunisian law. Disputes go to the courts of Tunis.",
]

DOCUMENTS = [
    ("employee-handbook.md", HANDBOOK.encode(), "Employee Handbook", "HR"),
    ("it-security-policy.md", SECURITY.encode(), "IT Security Policy", "IT"),
    ("politique-frais.txt", EXPENSES_FR.encode(), "Politique de remboursement des frais", "Finance"),
    ("contrat-medtrans.pdf", text_pdf(CONTRACT_PAGES, title="Supply agreement MedTrans"),
     "Supply agreement — MedTrans SARL", "Contracts"),
]


def psql(sql: str) -> str:
    return subprocess.run(
        ["docker", "compose", "exec", "-T", "db", "psql", "-U", settings.postgres_user,
         "-d", settings.postgres_db, "-Atc", sql],
        cwd=ROOT, check=True, capture_output=True, text=True,
    ).stdout.strip()


def reset() -> None:
    orgs = f"SELECT organization_id FROM memberships m JOIN users u ON u.id = m.user_id WHERE u.email LIKE '%@{DOMAIN}'"
    for org_id in psql(f"SELECT DISTINCT organization_id FROM ({orgs}) o").splitlines():
        folder = ROOT / settings.storage_dir / org_id
        if folder.is_dir():
            for f in folder.iterdir():
                f.unlink()
            folder.rmdir()
    psql(
        f"DELETE FROM billing_events WHERE organization_id IN ({orgs}); "
        f"DELETE FROM organizations WHERE id IN ({orgs}); "
        f"DELETE FROM outgoing_emails WHERE to_email LIKE '%@{DOMAIN}'; "
        f"DELETE FROM users WHERE email LIKE '%@{DOMAIN}'"
    )
    print("previous demo data deleted")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()
    if args.reset:
        reset()

    with httpx.Client(base_url=API, timeout=60) as api:
        tokens = {}
        for role, name, full_name in PEOPLE:
            email = f"{name}@{DOMAIN}"
            r = api.post("/auth/register", json={"email": email, "password": PASSWORD, "full_name": full_name})
            if r.status_code == 409:
                print(f"{email} already exists — run with --reset to start over")
                return 1
            r.raise_for_status()
            psql(f"UPDATE users SET email_verified_at = now() WHERE email = '{email}'")
            login = api.post("/auth/login", json={"email": email, "password": PASSWORD})
            login.raise_for_status()
            tokens[role] = {"Authorization": f"Bearer {login.json()['access_token']}"}

        org = api.post("/organizations", json={"name": ORG_NAME}, headers=tokens["owner"]).json()
        org_id = org["id"]
        for role, name, _ in PEOPLE[1:]:
            invitation = api.post(
                f"/organizations/{org_id}/invitations", headers=tokens["owner"],
                json={"email": f"{name}@{DOMAIN}", "role": role},
            ).json()
            api.post(f"/users/me/invitations/{invitation['id']}/accept", headers=tokens[role]).raise_for_status()
        print(f"organization {ORG_NAME}: 3 members")

        ids = []
        for filename, content, title, category in DOCUMENTS:
            r = api.post(
                f"/organizations/{org_id}/documents", headers=tokens["admin"],
                files={"file": (filename, content)}, data={"title": title, "category": category},
            )
            r.raise_for_status()
            ids.append(r.json()["id"])
        print(f"{len(ids)} documents uploaded — waiting for processing (worker + embeddings)…")

        deadline = time.time() + 300
        while time.time() < deadline:
            statuses = [api.get(f"/organizations/{org_id}/documents/{i}", headers=tokens["owner"]).json()["status"]
                        for i in ids]
            if all(s in ("ready", "failed") for s in statuses):
                break
            time.sleep(3)
        print("statuses:", ", ".join(statuses))

        print("\nDemo ready → http://localhost:3000")
        for role, name, _ in PEOPLE:
            print(f"  {role:<9} {name}@{DOMAIN}  /  {PASSWORD}")
        print("\nTry: “How many days of annual leave do we get?”, “What is the late delivery penalty with MedTrans?”,"
              " “Quel est le plafond pour un repas d'affaires ?”")
        return 0 if all(s == "ready" for s in statuses) else 1


if __name__ == "__main__":
    sys.exit(main())

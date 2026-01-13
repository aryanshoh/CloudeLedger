from __future__ import annotations

import csv
import io
from datetime import datetime
from decimal import Decimal
from typing import Iterable

from openpyxl import load_workbook

from extensions import db
from models import Rule, Account


def parse_date(value: str):
    value = (value or "").strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unsupported date format: {value}")


def parse_amount(value: str):
    value = (value or "").strip().replace(" ", "").replace(",", ".")
    return Decimal(value)


def parse_csv(file_bytes: bytes) -> list[dict]:
    text = file_bytes.decode("utf-8", errors="ignore")
    buf = io.StringIO(text)
    reader = csv.DictReader(buf)
    rows = []
    for r in reader:
        rows.append({
            "date": parse_date(r.get("date") or r.get("Date") or r.get("DATE")),
            "amount": parse_amount(r.get("amount") or r.get("Amount") or r.get("AMOUNT")),
            "description": (r.get("description") or r.get("Description") or "").strip(),
            "counterparty_name": (r.get("counterparty") or r.get("Counterparty") or r.get("payee") or "").strip() or None,
        })
    return rows


def parse_xlsx(file_bytes: bytes) -> list[dict]:
    wb = load_workbook(io.BytesIO(file_bytes), data_only=True)
    ws = wb.active
    # expected header: date | amount | description | counterparty
    header = []
    rows = []
    for i, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if i == 1:
            header = [str(x).strip().lower() if x is not None else "" for x in row]
            continue
        if all(x is None for x in row):
            continue
        data = dict(zip(header, row))
        rows.append({
            "date": parse_date(str(data.get("date") or data.get("transaction_date") or data.get("Дата") or "").strip()),
            "amount": parse_amount(str(data.get("amount") or data.get("Сумма") or "").strip()),
            "description": str(data.get("description") or data.get("Назначение") or "").strip(),
            "counterparty_name": str(data.get("counterparty") or data.get("Контрагент") or "").strip() or None,
        })
    return rows


def apply_rules(org_id: int, description: str, amount):
    rules = (
        db.session.query(Rule)
        .filter(Rule.org_id == org_id, Rule.active.is_(True))
        .order_by(Rule.priority.asc())
        .all()
    )

    text = (description or "").upper()
    for rule in rules:
        if rule.match_text.upper() in text:
            return {
                "debit": rule.debit_account,
                "credit": rule.credit_account,
                "category": rule.name,
            }

    # fallback heuristic
    if amount >= 0:
        return {"debit": "51", "credit": "90.01", "category": "Income (auto)"}
    return {"debit": "26", "credit": "51", "category": "Expense (auto)"}


def list_accounts_map(org_id: int) -> dict[str, str]:
    accounts = db.session.query(Account).filter_by(org_id=org_id).all()
    return {a.code: a.name for a in accounts}

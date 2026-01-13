from __future__ import annotations

from functools import wraps
from datetime import datetime, date, timedelta
from decimal import Decimal

from flask import session, redirect, url_for, request, abort
from flask_login import current_user

from extensions import db
from models import Organization, AuditLog, Posting, JournalEntry, BankLine, BankStatement


def get_current_org_id() -> int | None:
    return session.get("current_org_id")


def set_current_org_id(org_id: int) -> None:
    session["current_org_id"] = int(org_id)


def require_org_context() -> int:
    org_id = get_current_org_id()
    if not org_id:
        # default to user's own org
        if current_user.is_authenticated:
            org_id = current_user.org_id
            set_current_org_id(org_id)
        else:
            return None
    return org_id


def role_required(*roles):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for("main.login", next=request.path))
            if current_user.role not in roles:
                abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def log_audit(action: str, org_id: int, entity: str | None = None, entity_id: str | None = None, meta: dict | None = None, user_id: int | None = None):
    if user_id is None and current_user.is_authenticated:
        user_id = current_user.id
    entry = AuditLog(
        org_id=org_id,
        user_id=user_id,
        action=action,
        entity=entity,
        entity_id=str(entity_id) if entity_id is not None else None,
        meta_json=meta or None,
    )
    db.session.add(entry)
    db.session.commit()


def month_range(d: date):
    start = date(d.year, d.month, 1)
    if d.month == 12:
        end = date(d.year + 1, 1, 1)
    else:
        end = date(d.year, d.month + 1, 1)
    return start, end


def calc_kpis(org_id: int):
    today = date.today()
    start, end = month_range(today)

    q_postings = (
        db.session.query(Posting.amount, Posting.account_debit, Posting.account_credit, JournalEntry.date)
        .join(JournalEntry, JournalEntry.id == Posting.entry_id)
        .filter(JournalEntry.org_id == org_id, JournalEntry.status == "posted")
    )

    # rough cash balance = sum(debit 51) - sum(credit 51) overall
    cash = Decimal("0.00")
    income = Decimal("0.00")
    expense = Decimal("0.00")

    for amt, d_acc, c_acc, jdate in q_postings:
        if d_acc.startswith("51"):
            cash += Decimal(amt)
        if c_acc.startswith("51"):
            cash -= Decimal(amt)
        if start <= jdate < end:
            if c_acc.startswith("90"):
                income += Decimal(amt)
            if d_acc.startswith(("20", "26", "44", "91")):
                expense += Decimal(amt)

    ops_month = (
        db.session.query(JournalEntry)
        .filter(JournalEntry.org_id == org_id, JournalEntry.status == "posted", JournalEntry.date >= start, JournalEntry.date < end)
        .count()
    )

    imported_lines = (
        db.session.query(BankLine)
        .join(BankStatement, BankStatement.id == BankLine.statement_id)
        .filter(BankStatement.org_id == org_id, BankLine.created_at >= datetime.utcnow() - timedelta(days=60))
        .count()
    )

    return {
        "cash": cash,
        "income": income,
        "expense": expense,
        "ops_month": ops_month,
        "imported_lines": imported_lines,
    }


def human_dt(dt: datetime | None) -> str:
    if not dt:
        return "—"
    return dt.strftime("%Y-%m-%d %H:%M UTC")

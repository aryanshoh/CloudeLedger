from __future__ import annotations

from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import UserMixin

from extensions import db, login_manager


def utcnow():
    return datetime.utcnow()


class Organization(db.Model):
    __tablename__ = "organizations"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), nullable=False)
    plan = db.Column(db.String(32), nullable=False, default="Basic")
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    users = db.relationship("User", backref="organization", lazy=True)


class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(190), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(32), nullable=False, default="viewer")  # admin/accountant/viewer
    org_id = db.Column(db.Integer, db.ForeignKey("organizations.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    def is_admin(self) -> bool:
        return self.role == "admin"

    def is_accountant(self) -> bool:
        return self.role in {"admin", "accountant"}

    def can_view_org(self, org_id: int) -> bool:
        return self.is_admin() or self.org_id == org_id


@login_manager.user_loader
def load_user(user_id: str):
    return db.session.get(User, int(user_id))


class Counterparty(db.Model):
    __tablename__ = "counterparties"
    id = db.Column(db.Integer, primary_key=True)
    org_id = db.Column(db.Integer, db.ForeignKey("organizations.id"), nullable=False, index=True)
    name = db.Column(db.String(200), nullable=False)
    inn = db.Column(db.String(20), nullable=True)

    __table_args__ = (db.UniqueConstraint("org_id", "name", name="uq_counterparty_org_name"),)


class Account(db.Model):
    __tablename__ = "accounts"
    id = db.Column(db.Integer, primary_key=True)
    org_id = db.Column(db.Integer, db.ForeignKey("organizations.id"), nullable=False, index=True)
    code = db.Column(db.String(32), nullable=False)
    name = db.Column(db.String(200), nullable=False)

    __table_args__ = (db.UniqueConstraint("org_id", "code", name="uq_account_org_code"),)


class BankStatement(db.Model):
    __tablename__ = "bank_statements"
    id = db.Column(db.Integer, primary_key=True)
    org_id = db.Column(db.Integer, db.ForeignKey("organizations.id"), nullable=False, index=True)
    filename = db.Column(db.String(255), nullable=False)
    uploaded_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    status = db.Column(db.String(32), nullable=False, default="review")  # review/posted

    lines = db.relationship("BankLine", backref="statement", lazy=True, cascade="all, delete-orphan")


class BankLine(db.Model):
    __tablename__ = "bank_lines"
    id = db.Column(db.Integer, primary_key=True)
    statement_id = db.Column(db.Integer, db.ForeignKey("bank_statements.id"), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    description = db.Column(db.String(400), nullable=False)
    counterparty_name = db.Column(db.String(200), nullable=True)

    proposed_debit = db.Column(db.String(32), nullable=True)
    proposed_credit = db.Column(db.String(32), nullable=True)
    proposed_category = db.Column(db.String(80), nullable=True)

    status = db.Column(db.String(32), nullable=False, default="pending")  # pending/confirmed/rejected
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)


class JournalEntry(db.Model):
    __tablename__ = "journal_entries"
    id = db.Column(db.Integer, primary_key=True)
    org_id = db.Column(db.Integer, db.ForeignKey("organizations.id"), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False)
    description = db.Column(db.String(400), nullable=False)
    source = db.Column(db.String(32), nullable=False, default="manual")  # manual/import
    status = db.Column(db.String(32), nullable=False, default="posted")  # posted/draft
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    postings = db.relationship("Posting", backref="entry", lazy=True, cascade="all, delete-orphan")


class Posting(db.Model):
    __tablename__ = "postings"
    id = db.Column(db.Integer, primary_key=True)
    entry_id = db.Column(db.Integer, db.ForeignKey("journal_entries.id"), nullable=False, index=True)
    account_debit = db.Column(db.String(32), nullable=False)
    account_credit = db.Column(db.String(32), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)


class Rule(db.Model):
    __tablename__ = "rules"
    id = db.Column(db.Integer, primary_key=True)
    org_id = db.Column(db.Integer, db.ForeignKey("organizations.id"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    match_text = db.Column(db.String(120), nullable=False)  # substring
    debit_account = db.Column(db.String(32), nullable=False)
    credit_account = db.Column(db.String(32), nullable=False)
    priority = db.Column(db.Integer, nullable=False, default=100)
    active = db.Column(db.Boolean, nullable=False, default=True)

    __table_args__ = (db.Index("ix_rules_org_priority", "org_id", "priority"),)


class AuditLog(db.Model):
    __tablename__ = "audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    org_id = db.Column(db.Integer, db.ForeignKey("organizations.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)

    action = db.Column(db.String(80), nullable=False)
    entity = db.Column(db.String(80), nullable=True)
    entity_id = db.Column(db.String(80), nullable=True)

    at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    meta_json = db.Column(db.JSON, nullable=True)

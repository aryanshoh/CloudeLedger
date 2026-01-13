from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal

import click
from flask.cli import with_appcontext

from extensions import db
from models import Organization, User, Account, Rule, BankStatement, BankLine, JournalEntry, Posting, AuditLog
from utils import log_audit


@click.command("init-db")
@with_appcontext
def init_db_cmd():
    """Apply migrations (flask db upgrade)."""
    from flask_migrate import upgrade
    upgrade()
    click.echo("DB upgraded (migrations applied).")


@click.command("create-user")
@click.option("--email", required=True)
@click.option("--password", required=True)
@click.option("--role", default="viewer", type=click.Choice(["admin", "accountant", "viewer"]))
@click.option("--org", "org_id", required=True, type=int)
@with_appcontext
def create_user_cmd(email, password, role, org_id):
    org = db.session.get(Organization, org_id)
    if not org:
        raise click.ClickException(f"Organization {org_id} not found")

    existing = db.session.query(User).filter(User.email.ilike(email)).first()
    if existing:
        raise click.ClickException("User already exists")

    u = User(email=email.strip().lower(), role=role, org_id=org.id)
    u.set_password(password)
    db.session.add(u)
    db.session.commit()
    log_audit("user.create", org.id, entity="User", entity_id=u.id, meta={"email": u.email, "role": u.role}, user_id=u.id)
    click.echo(f"Created user #{u.id} ({u.email}) role={u.role} org={org.name}")


@click.command("seed-demo")
@with_appcontext
def seed_demo_cmd():
    """Seed demo data for screenshots."""
    if db.session.query(Organization).count() > 0:
        click.echo("Demo data already exists (organizations found). Skipping.")
        return

    org1 = Organization(name="Acme Bakery LLC", plan="Pro")
    org2 = Organization(name="Nordic Coffee GmbH", plan="Basic")
    db.session.add_all([org1, org2])
    db.session.flush()

    def add_accounts(org):
        accounts = [
            ("51", "Bank account"),
            ("90.01", "Revenue"),
            ("26", "General expenses"),
            ("60", "Accounts payable"),
            ("62", "Accounts receivable"),
            ("10", "Inventory"),
            ("68", "Taxes payable"),
            ("84", "Retained earnings"),
        ]
        for code, name in accounts:
            db.session.add(Account(org_id=org.id, code=code, name=name))

    add_accounts(org1)
    add_accounts(org2)

    # Rules for org1
    rules = [
        ("Stripe payouts", "STRIPE", "51", "90.01", 10),
        ("Bank fee", "FEE", "26", "51", 20),
        ("Office rent", "RENT", "26", "51", 30),
        ("Supplier invoice", "SUPPLIER", "10", "60", 40),
        ("Tax payment", "TAX", "68", "51", 50),
    ]
    for name, match_text, d, c, pr in rules:
        db.session.add(Rule(org_id=org1.id, name=name, match_text=match_text, debit_account=d, credit_account=c, priority=pr, active=True))

    db.session.flush()

    # Users
    admin = User(email="admin@demo.local", role="admin", org_id=org1.id)
    admin.set_password("admin123")
    accountant = User(email="accountant@demo.local", role="accountant", org_id=org1.id)
    accountant.set_password("account123")
    viewer = User(email="viewer@demo.local", role="viewer", org_id=org2.id)
    viewer.set_password("viewer123")
    db.session.add_all([admin, accountant, viewer])
    db.session.flush()

    # One statement with 30 lines (org1)
    st = BankStatement(org_id=org1.id, filename="demo_statement.csv", status="review")
    db.session.add(st)
    db.session.flush()

    base = date.today() - timedelta(days=25)
    descriptions_income = [
        "Stripe Payout INV-1023", "Stripe Payout INV-1024", "Client transfer", "Online order payment",
        "Invoice settlement", "Subscription payment",
    ]
    descriptions_expense = [
        "Office Rent January", "Bank Fee", "Supplier invoice #A-77", "Tax payment", "Coffee beans supplier",
        "Delivery service fee",
    ]

    def gen_line(i):
        d = base + timedelta(days=i % 25)
        if i % 2 == 0:
            amount = Decimal(random.choice(["120.00", "240.50", "399.99", "780.00", "99.00"]))
            desc = random.choice(descriptions_income)
            cp = random.choice(["Stripe", "Client A", "Client B", "Marketplace"])
        else:
            amount = -Decimal(random.choice(["15.00", "89.90", "250.00", "1000.00", "43.20"]))
            desc = random.choice(descriptions_expense)
            cp = random.choice(["Bank", "Landlord", "Supplier Co", "Tax Office"])
        return d, amount, desc, cp

    for i in range(30):
        d, amount, desc, cp = gen_line(i)
        # simple rule-ish: enforce keywords for some lines
        if "Stripe" in desc:
            desc = "STRIPE " + desc
        if "Rent" in desc:
            desc = "RENT " + desc
        if "Fee" in desc:
            desc = "FEE " + desc
        if "Supplier" in desc:
            desc = "SUPPLIER " + desc
        if "Tax" in desc:
            desc = "TAX " + desc

        from etl import apply_rules
        proposal = apply_rules(org1.id, desc, amount)
        db.session.add(BankLine(
            statement_id=st.id, date=d, amount=amount, description=desc,
            counterparty_name=cp,
            proposed_debit=proposal["debit"], proposed_credit=proposal["credit"], proposed_category=proposal["category"],
            status="pending" if i < 18 else random.choice(["confirmed", "rejected"]),
        ))

    # 20 journal entries (org1)
    for i in range(20):
        d = base + timedelta(days=i)
        source = "import" if i % 3 == 0 else "manual"
        desc = random.choice([
            "Monthly subscription revenue",
            "Office supplies",
            "Supplier payment",
            "Online sales batch",
            "Bank commission",
            "Tax prepayment",
        ])
        entry = JournalEntry(org_id=org1.id, date=d, description=desc, source=source, status="posted", created_by=admin.id)
        db.session.add(entry)
        db.session.flush()

        amt = Decimal(random.choice(["50.00", "120.00", "300.00", "950.00"]))
        if "revenue" in desc or "sales" in desc:
            db.session.add(Posting(entry_id=entry.id, account_debit="51", account_credit="90.01", amount=amt))
        elif "Tax" in desc or "tax" in desc:
            db.session.add(Posting(entry_id=entry.id, account_debit="68", account_credit="51", amount=amt))
        elif "Supplier" in desc:
            db.session.add(Posting(entry_id=entry.id, account_debit="10", account_credit="60", amount=amt))
        else:
            db.session.add(Posting(entry_id=entry.id, account_debit="26", account_credit="51", amount=amt))

    # Some audit logs (org1)
    db.session.add_all([
        AuditLog(org_id=org1.id, user_id=admin.id, action="seed.done", entity="System", entity_id="seed-demo", meta_json={"note": "Demo dataset created"}),
        AuditLog(org_id=org1.id, user_id=admin.id, action="auth.login", entity="User", entity_id=str(admin.id), meta_json={"email": admin.email}),
    ])

    db.session.commit()
    click.echo("Seeded demo data.")
    click.echo("Demo users:")
    click.echo("  admin@demo.local / admin123 (admin)")
    click.echo("  accountant@demo.local / account123 (accountant)")
    click.echo("  viewer@demo.local / viewer123 (viewer, org2)")

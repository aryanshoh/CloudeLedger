from __future__ import annotations

from datetime import datetime, date, timedelta
from decimal import Decimal
import io
import csv

from flask import (
    Blueprint, render_template, redirect, url_for, request, flash,
    session, send_file, abort
)
from sqlalchemy import text
from flask_login import login_user, logout_user, login_required, current_user
from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed, FileRequired
from wtforms import StringField, PasswordField, SubmitField, SelectField, DateField, HiddenField
from wtforms.validators import DataRequired, Email, Length, Optional

from extensions import db
from models import (
    Organization, User, Account, BankStatement, BankLine,
    JournalEntry, Posting, Rule, AuditLog
)
from utils import (
    get_current_org_id, set_current_org_id, require_org_context, role_required, log_audit, calc_kpis, human_dt
)
from etl import parse_csv as etl_parse_csv, parse_xlsx as etl_parse_xlsx, apply_rules, list_accounts_map

main = Blueprint("main", __name__)


# -------------------------
# Forms
# -------------------------
class LoginForm(FlaskForm):
    email = StringField("Email", validators=[DataRequired(), Length(max=190)])
    password = PasswordField("Password", validators=[DataRequired(), Length(min=3, max=128)])
    submit = SubmitField("Sign in")


class OrgSelectForm(FlaskForm):
    org_id = SelectField("Organization", coerce=int, validators=[DataRequired()])
    submit = SubmitField("Switch")


class ImportForm(FlaskForm):
    file = FileField("Bank statement (CSV/XLSX)", validators=[
        FileRequired(),
        FileAllowed(["csv", "xlsx"], "CSV or XLSX only")
    ])
    submit = SubmitField("Upload & Preview")


class LineEditForm(FlaskForm):
    proposed_debit = SelectField("Debit account", validators=[Optional()], choices=[])
    proposed_credit = SelectField("Credit account", validators=[Optional()], choices=[])
    proposed_category = StringField("Category", validators=[Optional(), Length(max=80)])
    submit = SubmitField("Save")


class ReportsForm(FlaskForm):
    date_from = DateField("From", validators=[DataRequired()], format="%Y-%m-%d")
    date_to = DateField("To", validators=[DataRequired()], format="%Y-%m-%d")
    submit = SubmitField("Generate")


# -------------------------
# Helpers
# -------------------------
def current_org():
    org_id = require_org_context()
    if not org_id:
        return None
    org = db.session.get(Organization, int(org_id))
    # If session contains an outdated org_id (e.g., old cookie after DB reset), fall back to user's org.
    if not org and current_user.is_authenticated:
        try:
            set_current_org_id(current_user.org_id)
            org = db.session.get(Organization, int(current_user.org_id))
        except Exception:
            org = None
    if not org:
        return None
    # access check
    if current_user.is_authenticated and not current_user.can_view_org(org.id):
        abort(403)
    return org


def breadcrumb(*items):
    # items: (label, url or None)
    out = []
    for label, u in items:
        out.append({"label": label, "url": u})
    return out


@main.before_request
def _ensure_org():
    if current_user.is_authenticated:
        if not get_current_org_id():
            set_current_org_id(current_user.org_id)


@main.app_context_processor
def _inject_globals():
    theme = request.cookies.get("theme", "light")
    org = None
    if current_user.is_authenticated:
        org = db.session.get(Organization, get_current_org_id() or current_user.org_id)
    return {
        "theme": theme,
        "current_org": org,
        "current_role": getattr(current_user, "role", None),
        "human_dt": human_dt,
        "now_utc": datetime.utcnow(),
        "fake_last_sync": datetime.utcnow() - timedelta(minutes=13),
        "app_version": current_app_version(),
        "app_region": current_app_region(),
        "app_provider": current_app_provider(),
    }


# -------------------------
# Auth
# -------------------------
@main.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))
    form = LoginForm()
    if form.validate_on_submit():
        user = db.session.query(User).filter(User.email.ilike(form.email.data.strip())).first()
        if user and user.check_password(form.password.data):
            login_user(user)
            set_current_org_id(user.org_id)
            log_audit("auth.login", user.org_id, entity="User", entity_id=user.id, meta={"email": user.email}, user_id=user.id)
            flash("Welcome back. Session is secured (CSRF enabled).", "success")
            return redirect(request.args.get("next") or url_for("main.dashboard"))
        flash("Invalid credentials.", "danger")
    return render_template("login.html", form=form, page_title="Sign in", breadcrumbs=breadcrumb(("Login", None)))


@main.route("/logout", methods=["POST"])
@login_required
def logout():
    org_id = get_current_org_id() or current_user.org_id
    log_audit("auth.logout", org_id, entity="User", entity_id=current_user.id, meta={"email": current_user.email})
    logout_user()
    flash("Signed out.", "info")
    return redirect(url_for("main.login"))


# -------------------------
# Theme toggle
# -------------------------
@main.route("/toggle-theme")
def toggle_theme():
    current = request.cookies.get("theme", "light")
    new = "dark" if current != "dark" else "light"
    resp = redirect(request.args.get("next") or request.referrer or url_for("main.dashboard"))
    resp.set_cookie("theme", new, max_age=60 * 60 * 24 * 365, samesite="Lax")
    return resp


# -------------------------
# Dashboard / Status
# -------------------------
@main.route("/")
@login_required
def dashboard():
    org = current_org()
    if not org:
        flash("Organization context is missing. Select an organization workspace (or run seed-demo).", "warning")
        return redirect(url_for("main.organizations"))
    kpi = calc_kpis(org.id)

    # chart: last 6 months income/expense
    points = []
    today = date.today()
    for i in range(5, -1, -1):
        m = (today.replace(day=1) - timedelta(days=i * 31)).replace(day=1)
        start = date(m.year, m.month, 1)
        end = (date(m.year + 1, 1, 1) if m.month == 12 else date(m.year, m.month + 1, 1))
        inc = Decimal("0.00")
        exp = Decimal("0.00")
        q = (
            db.session.query(Posting.amount, Posting.account_debit, Posting.account_credit)
            .join(JournalEntry, JournalEntry.id == Posting.entry_id)
            .filter(JournalEntry.org_id == org.id, JournalEntry.status == "posted", JournalEntry.date >= start, JournalEntry.date < end)
        )
        for amt, d_acc, c_acc in q:
            if str(c_acc).startswith("90"):
                inc += Decimal(amt)
            if str(d_acc).startswith(("20", "26", "44", "91")):
                exp += Decimal(amt)
        points.append({"label": start.strftime("%b %Y"), "income": float(inc), "expense": float(exp)})

    cloud_sync = {"enabled": True, "last_sync": datetime.utcnow() - timedelta(minutes=17)}
    return render_template(
        "dashboard.html",
        org=org,
        kpi=kpi,
        chart_points=points,
        cloud_sync=cloud_sync,
        page_title="Dashboard",
        breadcrumbs=breadcrumb(("Dashboard", None)),
    )


@main.route("/status")
@login_required
def status():
    org = current_org()
    if not org:
        flash("Organization context is missing. Select an organization workspace.", "warning")
        return redirect(url_for("main.organizations"))
    from flask import current_app
    started_at = getattr(current_app, "start_time_utc", datetime.utcnow())

    # db check
    db_ok = False
    latency_ms = None
    try:
        t0 = datetime.utcnow()
        db.session.execute(text("SELECT 1"))
        db_ok = True
        latency_ms = int((datetime.utcnow() - t0).total_seconds() * 1000)
    except Exception:
        db_ok = False

    cloud_sync = {"enabled": True, "last_sync": datetime.utcnow() - timedelta(minutes=12)}
    service = {
        "uptime": str(datetime.utcnow() - started_at).split(".")[0],
        "db_ok": db_ok,
        "latency_ms": latency_ms,
        "version": current_app_version(),
        "region": current_app_region(),
        "provider": current_app_provider(),
        "last_backup": datetime.utcnow() - timedelta(hours=9),
        "cloud_sync": cloud_sync,
    }
    return render_template(
        "status.html",
        org=org,
        service=service,
        page_title="Status",
        breadcrumbs=breadcrumb(("Status", None)),
    )


def current_app_version():
    from flask import current_app
    return current_app.config.get("APP_VERSION", "0.0.0")


def current_app_region():
    from flask import current_app
    return current_app.config.get("CLOUD_REGION", "eu-central")


def current_app_provider():
    from flask import current_app
    return current_app.config.get("CLOUD_PROVIDER", "VPS")


# -------------------------
# Organizations (cloud-ish multi-account)
# -------------------------
@main.route("/organizations", methods=["GET", "POST"])
@login_required
def organizations():
    org = current_org()
    form = OrgSelectForm()
    orgs = db.session.query(Organization).order_by(Organization.name.asc()).all()
    if not current_user.is_admin():
        orgs = [o for o in orgs if o.id == current_user.org_id]

    form.org_id.choices = [(o.id, f"{o.name} • Plan: {o.plan}") for o in orgs]
    form.org_id.data = org.id if org else (orgs[0].id if orgs else None)

    if form.validate_on_submit():
        selected = db.session.get(Organization, form.org_id.data)
        if not selected:
            abort(404)
        if not current_user.can_view_org(selected.id):
            abort(403)
        set_current_org_id(selected.id)
        log_audit("org.switch", selected.id, entity="Organization", entity_id=selected.id, meta={"name": selected.name})
        flash(f"Organization switched to: {selected.name}", "success")
        return redirect(url_for("main.dashboard"))

    return render_template(
        "organizations.html",
        org=org,
        orgs=orgs,
        form=form,
        page_title="Organization",
        breadcrumbs=breadcrumb(("Organization", None)),
    )


# -------------------------
# Import flow
# -------------------------
@main.route("/import", methods=["GET", "POST"])
@login_required
@role_required("admin", "accountant")
def import_statement():
    org = current_org()
    if not org:
        flash("Select an organization workspace first.", "warning")
        return redirect(url_for("main.organizations"))
    form = ImportForm()
    statements = (
        db.session.query(BankStatement)
        .filter_by(org_id=org.id)
        .order_by(BankStatement.uploaded_at.desc())
        .limit(10)
        .all()
    )

    if form.validate_on_submit():
        f = form.file.data
        filename = getattr(f, "filename", "statement.csv")
        raw = f.read()

        if filename.lower().endswith(".xlsx"):
            rows = etl_parse_xlsx(raw)
        else:
            rows = etl_parse_csv(raw)

        st = BankStatement(org_id=org.id, filename=filename, status="review")
        db.session.add(st)
        db.session.flush()

        for r in rows:
            proposal = apply_rules(org.id, r["description"], r["amount"])
            line = BankLine(
                statement_id=st.id,
                date=r["date"],
                amount=r["amount"],
                description=r["description"] or "(no description)",
                counterparty_name=r.get("counterparty_name"),
                proposed_debit=proposal["debit"],
                proposed_credit=proposal["credit"],
                proposed_category=proposal["category"],
                status="pending",
            )
            db.session.add(line)

        db.session.commit()
        log_audit("import.upload", org.id, entity="BankStatement", entity_id=st.id, meta={"filename": filename, "lines": len(rows)})
        flash(f"Imported {len(rows)} lines. Auto-classification applied.", "success")
        return redirect(url_for("main.import_review", statement_id=st.id))

    return render_template(
        "import.html",
        org=org,
        form=form,
        statements=statements,
        page_title="Import",
        breadcrumbs=breadcrumb(("Import", None)),
    )


@main.route("/import/<int:statement_id>/review", methods=["GET", "POST"])
@login_required
@role_required("admin", "accountant")
def import_review(statement_id: int):
    org = current_org()
    if not org:
        flash("Select an organization workspace first.", "warning")
        return redirect(url_for("main.organizations"))
    st = db.session.get(BankStatement, statement_id)
    if not st or st.org_id != org.id:
        abort(404)

    status_filter = request.args.get("status", "pending")
    q = db.session.query(BankLine).filter_by(statement_id=st.id)
    if status_filter in {"pending", "confirmed", "rejected"}:
        q = q.filter(BankLine.status == status_filter)
    lines = q.order_by(BankLine.date.desc(), BankLine.id.desc()).limit(200).all()

    accounts_map = list_accounts_map(org.id)

    pending_count = db.session.query(BankLine).filter_by(statement_id=st.id, status="pending").count()

    return render_template(
        "import_review.html",
        org=org,
        statement=st,
        lines=lines,
        accounts_map=accounts_map,
        pending_count=pending_count,
        status_filter=status_filter,
        page_title="Import Review",
        breadcrumbs=breadcrumb(("Import", url_for("main.import_statement")), (f"Review #{st.id}", None)),
    )


@main.route("/import/line/<int:line_id>/edit", methods=["GET", "POST"])
@login_required
@role_required("admin", "accountant")
def import_line_edit(line_id: int):
    org = current_org()
    if not org:
        flash("Select an organization workspace first.", "warning")
        return redirect(url_for("main.organizations"))
    line = db.session.get(BankLine, line_id)
    if not line:
        abort(404)
    st = db.session.get(BankStatement, line.statement_id)
    if st.org_id != org.id:
        abort(403)

    accounts = db.session.query(Account).filter_by(org_id=org.id).order_by(Account.code.asc()).all()
    choices = [("", "—")] + [(a.code, f"{a.code} — {a.name}") for a in accounts]

    form = LineEditForm()
    form.proposed_debit.choices = choices
    form.proposed_credit.choices = choices

    if request.method == "GET":
        form.proposed_debit.data = line.proposed_debit or ""
        form.proposed_credit.data = line.proposed_credit or ""
        form.proposed_category.data = line.proposed_category or ""

    if form.validate_on_submit():
        line.proposed_debit = form.proposed_debit.data or None
        line.proposed_credit = form.proposed_credit.data or None
        line.proposed_category = form.proposed_category.data or None
        db.session.commit()
        log_audit("import.line_edit", org.id, entity="BankLine", entity_id=line.id, meta={"debit": line.proposed_debit, "credit": line.proposed_credit})
        flash("Proposal updated.", "success")
        return redirect(url_for("main.import_review", statement_id=st.id))

    return render_template(
        "import_line_edit.html",
        org=org,
        line=line,
        statement=st,
        form=form,
        page_title="Edit Import Line",
        breadcrumbs=breadcrumb(("Import", url_for("main.import_statement")), (f"Review #{st.id}", url_for("main.import_review", statement_id=st.id)), ("Edit line", None)),
    )


def _create_entry_from_line(org_id: int, line: BankLine) -> JournalEntry:
    amount = Decimal(line.amount)
    amt = abs(amount)
    desc = f"{line.description}"
    if line.counterparty_name:
        desc = f"{line.counterparty_name} — {desc}"

    entry = JournalEntry(
        org_id=org_id,
        date=line.date,
        description=desc[:400],
        source="import",
        status="posted",
        created_by=current_user.id,
    )
    db.session.add(entry)
    db.session.flush()

    debit = line.proposed_debit or ("51" if amount >= 0 else "26")
    credit = line.proposed_credit or ("90.01" if amount >= 0 else "51")

    posting = Posting(entry_id=entry.id, account_debit=debit, account_credit=credit, amount=amt)
    db.session.add(posting)
    db.session.flush()
    return entry


@main.route("/import/line/<int:line_id>/confirm", methods=["POST"])
@login_required
@role_required("admin", "accountant")
def import_line_confirm(line_id: int):
    org = current_org()
    if not org:
        flash("Select an organization workspace first.", "warning")
        return redirect(url_for("main.organizations"))
    line = db.session.get(BankLine, line_id)
    if not line:
        abort(404)
    st = db.session.get(BankStatement, line.statement_id)
    if st.org_id != org.id:
        abort(403)
    if line.status != "pending":
        flash("Line already processed.", "warning")
        return redirect(url_for("main.import_review", statement_id=st.id))

    entry = _create_entry_from_line(org.id, line)
    line.status = "confirmed"
    db.session.commit()
    log_audit("import.line_confirm", org.id, entity="JournalEntry", entity_id=entry.id, meta={"line_id": line.id})
    flash("Line confirmed → Journal entry created.", "success")
    return redirect(url_for("main.import_review", statement_id=st.id))


@main.route("/import/line/<int:line_id>/reject", methods=["POST"])
@login_required
@role_required("admin", "accountant")
def import_line_reject(line_id: int):
    org = current_org()
    if not org:
        flash("Select an organization workspace first.", "warning")
        return redirect(url_for("main.organizations"))
    line = db.session.get(BankLine, line_id)
    if not line:
        abort(404)
    st = db.session.get(BankStatement, line.statement_id)
    if st.org_id != org.id:
        abort(403)

    if line.status == "rejected":
        flash("Already rejected.", "info")
        return redirect(url_for("main.import_review", statement_id=st.id))

    line.status = "rejected"
    db.session.commit()
    log_audit("import.line_reject", org.id, entity="BankLine", entity_id=line.id)
    flash("Line rejected.", "secondary")
    return redirect(url_for("main.import_review", statement_id=st.id))


@main.route("/import/<int:statement_id>/confirm-all", methods=["POST"])
@login_required
@role_required("admin", "accountant")
def import_confirm_all(statement_id: int):
    org = current_org()
    if not org:
        flash("Select an organization workspace first.", "warning")
        return redirect(url_for("main.organizations"))
    st = db.session.get(BankStatement, statement_id)
    if not st or st.org_id != org.id:
        abort(404)

    lines = db.session.query(BankLine).filter_by(statement_id=st.id, status="pending").order_by(BankLine.id.asc()).all()
    count = 0
    for line in lines:
        _create_entry_from_line(org.id, line)
        line.status = "confirmed"
        count += 1

    db.session.commit()
    log_audit("import.confirm_all", org.id, entity="BankStatement", entity_id=st.id, meta={"confirmed": count})
    flash(f"Confirmed {count} lines.", "success")
    return redirect(url_for("main.import_review", statement_id=st.id))


# -------------------------
# Ledger
# -------------------------
@main.route("/ledger")
@login_required
def ledger():
    org = current_org()
    if not org:
        flash("Select an organization workspace first.", "warning")
        return redirect(url_for("main.organizations"))
    q = db.session.query(JournalEntry).filter_by(org_id=org.id).order_by(JournalEntry.date.desc(), JournalEntry.id.desc())

    source = request.args.get("source")
    if source in {"manual", "import"}:
        q = q.filter(JournalEntry.source == source)

    date_from = request.args.get("from")
    date_to = request.args.get("to")
    if date_from:
        try:
            q = q.filter(JournalEntry.date >= datetime.strptime(date_from, "%Y-%m-%d").date())
        except ValueError:
            pass
    if date_to:
        try:
            q = q.filter(JournalEntry.date <= datetime.strptime(date_to, "%Y-%m-%d").date())
        except ValueError:
            pass

    entries = q.limit(200).all()
    return render_template(
        "ledger.html",
        org=org,
        entries=entries,
        page_title="Ledger",
        breadcrumbs=breadcrumb(("Ledger", None)),
    )


@main.route("/entry/<int:entry_id>")
@login_required
def entry_detail(entry_id: int):
    org = current_org()
    if not org:
        flash("Select an organization workspace first.", "warning")
        return redirect(url_for("main.organizations"))
    entry = db.session.get(JournalEntry, entry_id)
    if not entry or entry.org_id != org.id:
        abort(404)

    accounts_map = list_accounts_map(org.id)
    return render_template(
        "entry_detail.html",
        org=org,
        entry=entry,
        accounts_map=accounts_map,
        page_title=f"Entry #{entry.id}",
        breadcrumbs=breadcrumb(("Ledger", url_for("main.ledger")), (f"Entry #{entry.id}", None)),
    )


# -------------------------
# Reports
# -------------------------
def _report_compute(org_id: int, d_from: date, d_to: date):
    # Balance: net per account (debits - credits) for the interval
    q = (
        db.session.query(Posting.amount, Posting.account_debit, Posting.account_credit)
        .join(JournalEntry, JournalEntry.id == Posting.entry_id)
        .filter(JournalEntry.org_id == org_id, JournalEntry.status == "posted", JournalEntry.date >= d_from, JournalEntry.date <= d_to)
    )

    bal = {}
    income = Decimal("0.00")
    expense = Decimal("0.00")

    for amt, d_acc, c_acc in q:
        amt = Decimal(amt)
        bal.setdefault(str(d_acc), Decimal("0.00"))
        bal.setdefault(str(c_acc), Decimal("0.00"))
        bal[str(d_acc)] += amt
        bal[str(c_acc)] -= amt

        if str(c_acc).startswith("90"):
            income += amt
        if str(d_acc).startswith(("20", "26", "44", "91")):
            expense += amt

    # split simplistic: assets are positive, liabilities/equity are negative
    assets = {k: v for k, v in bal.items() if v >= 0}
    liabilities = {k: v for k, v in bal.items() if v < 0}

    return {
        "balance": {"assets": assets, "liabilities": liabilities, "net": sum(bal.values()) if bal else Decimal("0.00")},
        "pnl": {"income": income, "expense": expense, "profit": income - expense},
    }


@main.route("/reports", methods=["GET", "POST"])
@login_required
def reports():
    org = current_org()
    if not org:
        flash("Select an organization workspace first.", "warning")
        return redirect(url_for("main.organizations"))
    today = date.today()
    default_from = date(today.year, today.month, 1)
    default_to = today

    form = ReportsForm()
    if request.method == "GET":
        form.date_from.data = default_from
        form.date_to.data = default_to

    report = None
    if form.validate_on_submit():
        d_from = form.date_from.data
        d_to = form.date_to.data
        if d_from > d_to:
            flash("Invalid period: From > To.", "danger")
        else:
            report = _report_compute(org.id, d_from, d_to)
            log_audit("reports.generate", org.id, entity="Report", entity_id="Balance+P&L", meta={"from": str(d_from), "to": str(d_to)})

    accounts_map = list_accounts_map(org.id)
    return render_template(
        "reports.html",
        org=org,
        form=form,
        report=report,
        accounts_map=accounts_map,
        page_title="Reports",
        breadcrumbs=breadcrumb(("Reports", None)),
    )


@main.route("/reports/export.csv")
@login_required
def reports_export_csv():
    org = current_org()
    if not org:
        abort(400)
    d_from = request.args.get("from")
    d_to = request.args.get("to")
    if not d_from or not d_to:
        abort(400)
    d_from = datetime.strptime(d_from, "%Y-%m-%d").date()
    d_to = datetime.strptime(d_to, "%Y-%m-%d").date()
    report = _report_compute(org.id, d_from, d_to)

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Section", "Account", "Amount"])
    for acc, amt in sorted(report["balance"]["assets"].items()):
        w.writerow(["Assets", acc, f"{amt:.2f}"])
    for acc, amt in sorted(report["balance"]["liabilities"].items()):
        w.writerow(["Liabilities", acc, f"{amt:.2f}"])
    w.writerow([])
    w.writerow(["P&L", "Income", f"{report['pnl']['income']:.2f}"])
    w.writerow(["P&L", "Expense", f"{report['pnl']['expense']:.2f}"])
    w.writerow(["P&L", "Profit", f"{report['pnl']['profit']:.2f}"])

    log_audit("reports.export_csv", org.id, entity="Report", entity_id="csv", meta={"from": str(d_from), "to": str(d_to)})
    data = buf.getvalue().encode("utf-8")
    return send_file(io.BytesIO(data), as_attachment=True, download_name=f"cloudledger_reports_{d_from}_{d_to}.csv", mimetype="text/csv")


@main.route("/reports/export.pdf")
@login_required
def reports_export_pdf():
    org = current_org()
    if not org:
        abort(400)
    d_from = request.args.get("from")
    d_to = request.args.get("to")
    if not d_from or not d_to:
        abort(400)
    d_from = datetime.strptime(d_from, "%Y-%m-%d").date()
    d_to = datetime.strptime(d_to, "%Y-%m-%d").date()
    report = _report_compute(org.id, d_from, d_to)

    # minimal PDF via reportlab (good-looking enough for screenshots)
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=A4)
    w, h = A4

    y = h - 60
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, y, "CloudLedger — Financial Reports")
    y -= 22
    c.setFont("Helvetica", 10)
    c.drawString(40, y, f"Organization: {org.name}")
    y -= 14
    c.drawString(40, y, f"Period: {d_from} → {d_to}")
    y -= 18

    c.setFont("Helvetica-Bold", 12)
    c.drawString(40, y, "Balance (simplified)")
    y -= 16

    c.setFont("Helvetica", 10)
    c.drawString(40, y, "Assets:")
    y -= 14
    for acc, amt in sorted(report["balance"]["assets"].items())[:20]:
        c.drawString(55, y, f"{acc}")
        c.drawRightString(w - 40, y, f"{amt:.2f}")
        y -= 12
        if y < 80:
            c.showPage()
            y = h - 60

    y -= 6
    c.drawString(40, y, "Liabilities:")
    y -= 14
    for acc, amt in sorted(report["balance"]["liabilities"].items())[:20]:
        c.drawString(55, y, f"{acc}")
        c.drawRightString(w - 40, y, f"{amt:.2f}")
        y -= 12
        if y < 80:
            c.showPage()
            y = h - 60

    y -= 12
    c.setFont("Helvetica-Bold", 12)
    c.drawString(40, y, "Profit & Loss (simplified)")
    y -= 16
    c.setFont("Helvetica", 10)
    c.drawString(55, y, "Income")
    c.drawRightString(w - 40, y, f"{report['pnl']['income']:.2f}")
    y -= 12
    c.drawString(55, y, "Expense")
    c.drawRightString(w - 40, y, f"{report['pnl']['expense']:.2f}")
    y -= 12
    c.setFont("Helvetica-Bold", 10)
    c.drawString(55, y, "Profit")
    c.drawRightString(w - 40, y, f"{report['pnl']['profit']:.2f}")

    y -= 22
    c.setFont("Helvetica-Oblique", 8)
    c.drawString(40, y, "Note: MVP export for demo/screenshots. Values are computed from journal postings.")
    c.showPage()
    c.save()

    out.seek(0)
    log_audit("reports.export_pdf", org.id, entity="Report", entity_id="pdf", meta={"from": str(d_from), "to": str(d_to)})
    return send_file(out, as_attachment=True, download_name=f"cloudledger_reports_{d_from}_{d_to}.pdf", mimetype="application/pdf")


# -------------------------
# Audit log
# -------------------------
@main.route("/audit")
@login_required
@role_required("admin")
def audit():
    org = current_org()
    if not org:
        flash("Select an organization workspace first.", "warning")
        return redirect(url_for("main.organizations"))
    q = (
        db.session.query(AuditLog, User.email)
        .outerjoin(User, User.id == AuditLog.user_id)
        .filter(AuditLog.org_id == org.id)
        .order_by(AuditLog.at.desc())
        .limit(200)
        .all()
    )
    return render_template(
        "audit.html",
        org=org,
        rows=q,
        page_title="Audit log",
        breadcrumbs=breadcrumb(("Audit log", None)),
    )

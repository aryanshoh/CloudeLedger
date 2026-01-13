from __future__ import annotations

from datetime import datetime

from flask import Flask, render_template
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config
from extensions import db, login_manager, csrf, migrate
from routes import main
import cli as cli_commands


app = Flask(__name__)
app.config.from_object(Config)

# If behind a reverse proxy on VPS (nginx/traefik), this makes URLs work correctly.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# Extensions
db.init_app(app)
login_manager.init_app(app)
csrf.init_app(app)
migrate.init_app(app, db)

login_manager.login_view = "main.login"
login_manager.login_message_category = "info"

# App metadata
app.start_time_utc = datetime.utcnow()

# Blueprints
app.register_blueprint(main)

# CLI
app.cli.add_command(cli_commands.init_db_cmd)
app.cli.add_command(cli_commands.seed_demo_cmd)
app.cli.add_command(cli_commands.create_user_cmd)


# Error pages (nice for screenshots)
@app.errorhandler(403)
def forbidden(e):
    return render_template("errors/403.html", page_title="Forbidden", breadcrumbs=[{"label": "Forbidden", "url": None}]), 403


@app.errorhandler(404)
def not_found(e):
    return render_template("errors/404.html", page_title="Not found", breadcrumbs=[{"label": "Not found", "url": None}]), 404


if __name__ == "__main__":
    app.run(debug=True)

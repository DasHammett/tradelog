from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate

db = SQLAlchemy()
migrate = Migrate()


def create_app(config_object="config.Config"):
    # Static files live under /tradelog so the existing nginx location serves them
    app = Flask(__name__, static_url_path="/tradelog/static")
    app.config.from_object(config_object)

    from app.markdown_utils import render_markdown, markdown_preview
    app.jinja_env.filters["markdown"] = render_markdown
    app.jinja_env.filters["md_preview"] = markdown_preview

    db.init_app(app)
    migrate.init_app(app, db)

    from app.routes.dashboard import dashboard_bp
    from app.routes.trades import trades_bp
    from app.routes.journal import journal_bp
    from app.routes.imports import imports_bp
    from app.routes.calendar import calendar_bp

    app.register_blueprint(dashboard_bp)
    app.register_blueprint(trades_bp)
    app.register_blueprint(journal_bp)
    app.register_blueprint(imports_bp)
    app.register_blueprint(calendar_bp)

    from app.cli import register_commands
    register_commands(app)

    # Start background scheduler
    from app.services.scheduler import start_scheduler
    start_scheduler(app)

    return app

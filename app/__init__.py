"""Book club voting app (Flask)."""
import logging
from datetime import timedelta

from flask import Flask, g

from . import db
from .config import Config


def create_app(cfg=None):
    cfg = cfg or Config.from_env()
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=cfg.secret_key,
        SESSION_COOKIE_SECURE=cfg.secure_cookies,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        MAX_CONTENT_LENGTH=256 * 1024,
    )
    app.extensions['bookclub'] = cfg
    logging.basicConfig(level=logging.INFO)

    conn = db.connect(cfg.database_path)
    db.init_schema(conn)
    db.ensure_club(conn, cfg.club_id, cfg.club_name)
    conn.close()

    @app.teardown_appcontext
    def close_db(exc):
        conn = g.pop('db', None)
        if conn is not None:
            conn.close()

    from . import admin, auth, views
    auth.init_app(app)
    app.register_blueprint(auth.bp)
    app.register_blueprint(views.bp)
    app.register_blueprint(admin.bp)
    views.init_filters(app)
    return app

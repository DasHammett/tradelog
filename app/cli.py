"""Flask CLI commands: flask --app wsgi <command>"""
import click

from app import db
from app.models import CandleCache


def register_commands(app):

    @app.cli.command("backfill-candles")
    def backfill_candles():
        """Cache 1-min bars for past trades (slow: respects the API rate limit)."""
        from app.services.candle_cache import backfill
        backfill(log=click.echo)

    @app.cli.command("clear-candles")
    @click.confirmation_option(prompt="Delete all cached market data?")
    def clear_candles():
        """Delete the cached market data (e.g. when the data licence ends)."""
        n = CandleCache.query.delete()
        db.session.commit()
        click.echo(f"Deleted {n} cached symbol-day(s).")

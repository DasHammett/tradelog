from flask import Blueprint, render_template, request
from app.services.metrics import get_dashboard_metrics, get_closed_months

dashboard_bp = Blueprint("dashboard", __name__)

VALID_PERIODS = ("wtd", "mtd", "ytd", "all")


@dashboard_bp.route("/tradelog/")
@dashboard_bp.route("/tradelog")
def index():
    period = request.args.get("period", "mtd")
    if period not in VALID_PERIODS:
        period = "mtd"
    # A closed month (?month=YYYY-MM) overrides the period buttons.
    # Anything not in the list (bad value, current month, empty month) is ignored.
    months = get_closed_months()
    month = next((m for m in months if m.strftime("%Y-%m") == request.args.get("month")), None)
    if month:
        period = "month"
    metrics = get_dashboard_metrics(period=period, month=month)
    return render_template("dashboard.html", metrics=metrics, period=period,
                           months=months, month=month)
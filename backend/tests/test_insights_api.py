"""Budgets API and the Mini App home dashboard aggregate."""

from datetime import date, datetime, timedelta, timezone

from domain.insights import _previous_month_same_period, current_streak
from test_public_v2_api import api_client  # noqa: F401


def _expense(client, amount, description, category, key, when=None):
    payload = {
        "direction": "expense",
        "amount": amount,
        "currency": "INR",
        "description": description,
        "category": category,
        "timezone": "UTC",
        "idempotency_key": key,
    }
    if when:
        payload["transaction_at_local"] = when
    response = client.post("/api/v2/ledger", json=payload)
    assert response.status_code == 201, response.text


def test_budget_crud_is_owner_scoped(api_client):  # noqa: F811
    client, identity = api_client
    created = client.put(
        "/api/v2/budgets",
        json={"category": "Food", "amount": "3000", "currency": "inr"},
    )
    assert created.status_code == 200, created.text
    budget = created.json()
    assert budget["category"] == "food" and budget["limit_minor"] == 300000

    _expense(client, "1500", "groceries", "food", "insights-budget-1")
    listed = client.get("/api/v2/budgets").json()
    assert listed[0]["spent_minor"] == 150000 and listed[0]["percent"] == 50

    assert (
        client.put(
            "/api/v2/budgets",
            json={"category": "food", "amount": "-1", "currency": "INR"},
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/api/v2/budgets",
            json={"category": "food", "amount": "10", "currency": "ZZZ"},
        ).status_code
        == 422
    )

    identity["telegram_id"] = 2002
    assert client.get("/api/v2/budgets").json() == []
    assert client.delete(f"/api/v2/budgets/{budget['id']}").status_code == 404

    identity["telegram_id"] = 1001
    assert client.delete(f"/api/v2/budgets/{budget['id']}").status_code == 204
    assert client.get("/api/v2/budgets").json() == []


def test_overview_returns_dashboard_series(api_client):  # noqa: F811
    client, identity = api_client
    _expense(client, "200", "lunch", "food", "insights-1")
    _expense(client, "100", "metro", "travel", "insights-2")
    _expense(client, "50", "chai", None, "insights-3")
    client.put(
        "/api/v2/budgets", json={"category": "food", "amount": "250", "currency": "INR"}
    )
    client.post(
        "/api/v2/work-logs",
        json={"original_text": "Shipped budgets", "idempotency_key": "insights-w1"},
    )

    overview = client.get("/api/v2/insights/overview")
    assert overview.status_code == 200, overview.text
    data = overview.json()
    spending = data["spending"]
    assert spending["currency"] == "INR"
    assert len(spending["daily"]) == 14
    assert spending["daily"][-1]["amount_minor"] == 35000
    assert spending["month_expense_minor"] == 35000
    assert spending["month_by_category"][0] == {
        "category": "food",
        "amount_minor": 20000,
    }
    assert {"category": "other", "amount_minor": 5000} in spending["month_by_category"]
    assert data["budgets"][0]["percent"] == 80
    assert data["activity"]["streak_days"] == 1
    assert data["activity"]["work_logs_daily"][-1]["count"] == 1
    assert len(data["nutrition"]["daily_calories"]) == 7

    identity["telegram_id"] = 2002
    empty = client.get("/api/v2/insights/overview").json()
    assert empty["spending"]["month_expense_minor"] == 0
    assert empty["budgets"] == [] and empty["activity"]["streak_days"] == 0


def test_streak_counts_back_from_today_or_yesterday():
    today = date(2026, 12, 9)
    days = {today - timedelta(days=offset) for offset in (1, 2, 3, 5)}
    assert current_streak(days, today) == 3
    assert current_streak(days | {today}, today) == 4
    assert current_streak(set(), today) == 0


def test_previous_month_period_is_clamped_to_month_length():
    assert _previous_month_same_period(date(2026, 3, 31)) == (
        date(2026, 2, 1),
        date(2026, 2, 28),
    )
    assert _previous_month_same_period(date(2026, 1, 9)) == (
        date(2025, 12, 1),
        date(2025, 12, 9),
    )


def test_old_spending_is_outside_the_window(api_client):  # noqa: F811
    client, _ = api_client
    old = (datetime.now(timezone.utc) - timedelta(days=90)).strftime(
        "%Y-%m-%dT%H:%M:%S"
    )
    _expense(client, "999", "old trip", "travel", "insights-old", when=old)
    data = client.get("/api/v2/insights/overview").json()
    assert sum(day["amount_minor"] for day in data["spending"]["daily"]) == 0
    assert data["spending"]["month_expense_minor"] == 0

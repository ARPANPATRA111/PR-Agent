"""Monthly budgets: limits, threshold alerts, isolation and the Telegram flow."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from config import settings
from domain.budgets import (
    MAX_BUDGETS,
    BudgetService,
    budget_warning_for,
    format_budget_overview,
)
from domain.errors import DomainError
from domain.schemas import LedgerCreate
from domain.services import DomainServices
from public_models import Budget, LedgerEntry, PublicBase
from test_telegram_crud import bot_and_factory, telegram_message  # noqa: F401


@pytest.fixture
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    PublicBase.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        yield db
    engine.dispose()


def _owner(db, telegram_id: int = 1) -> int:
    return DomainServices(db).ensure_owner(telegram_id=telegram_id, first_name="T").id


def _spend(db, owner_id, amount, category="food", currency="INR", when=None):
    row = DomainServices(db).create_ledger_entry(
        owner_id,
        LedgerCreate(
            direction="expense",
            amount=Decimal(amount),
            currency=currency,
            description=f"{category} spend",
            category=category,
            timezone="UTC",
            transaction_at_local=when,
        ),
    )
    return row, budget_warning_for(db, row)


def test_set_budget_creates_then_updates_one_row(session):
    owner = _owner(session)
    budgets = BudgetService(session)
    first = budgets.set_budget(owner, "  Food ", Decimal("3000"), "inr")
    second = budgets.set_budget(owner, "food", Decimal("4000"), "INR")
    assert first.id == second.id
    assert second.category == "food" and second.monthly_limit_minor == 400000
    assert session.query(Budget).count() == 1


@pytest.mark.parametrize(
    "category, amount, currency",
    [("", "10", "INR"), ("food", "0", "INR"), ("food", "10", "RUPEES")],
)
def test_invalid_budgets_are_rejected(session, category, amount, currency):
    owner = _owner(session)
    with pytest.raises(DomainError):
        BudgetService(session).set_budget(owner, category, Decimal(amount), currency)


def test_budget_count_is_capped(session):
    owner = _owner(session)
    budgets = BudgetService(session)
    for index in range(MAX_BUDGETS):
        budgets.set_budget(owner, f"category {index}", Decimal("10"), "INR")
    with pytest.raises(DomainError):
        budgets.set_budget(owner, "one more", Decimal("10"), "INR")


def test_alerts_fire_once_at_eighty_and_once_at_one_hundred_percent(session):
    owner = _owner(session)
    BudgetService(session).set_budget(owner, "food", Decimal("1000"), "INR")
    assert _spend(session, owner, "500")[1] == ""
    crossed_80 = _spend(session, owner, "350")[1]
    assert "85%" in crossed_80 and "food" in crossed_80
    assert _spend(session, owner, "100")[1] == ""  # 95%: no repeat warning
    exceeded = _spend(session, owner, "100")[1]
    assert "exceeded" in exceeded and "₹1,050" in exceeded
    assert _spend(session, owner, "10")[1] == ""  # already over: stays quiet


def test_other_categories_currencies_and_months_do_not_count(session):
    owner = _owner(session)
    budgets = BudgetService(session)
    budgets.set_budget(owner, "food", Decimal("100"), "INR")
    _spend(session, owner, "90", category="travel")
    _spend(session, owner, "90", currency="USD")
    _spend(session, owner, "90", when=datetime(2020, 1, 15, 12, 0))
    progress = budgets.progress(owner)
    assert progress[0].spent_minor == 0


def test_budgets_are_private_to_their_owner(session):
    alice, bob = _owner(session, 1), _owner(session, 2)
    BudgetService(session).set_budget(alice, "food", Decimal("100"), "INR")
    _spend(session, bob, "95")
    assert BudgetService(session).progress(bob) == []
    assert BudgetService(session).progress(alice)[0].spent_minor == 0
    assert BudgetService(session).delete_budget_by_category(bob, "food") == 0


def test_overview_lists_most_used_first(session):
    owner = _owner(session)
    budgets = BudgetService(session)
    budgets.set_budget(owner, "food", Decimal("100"), "INR")
    budgets.set_budget(owner, "travel", Decimal("100"), "INR")
    _spend(session, owner, "90", category="travel")
    text = format_budget_overview(budgets.progress(owner))
    assert text.index("Travel") < text.index("Food")
    assert "⚠️" in text and "90%" in text
    assert "No budgets yet" in format_budget_overview([])


@pytest.fixture
def indian_owner(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "Asia/Kolkata")
    monkeypatch.setattr(settings, "ai_agent_enabled", False)


@pytest.mark.asyncio
async def test_budget_flow_through_the_bot(bot_and_factory, indian_owner):  # noqa: F811
    bot, factory = bot_and_factory
    await bot._handle_bounded_text(
        telegram_message("set food budget to 1000", 80), 8000
    )
    assert (
        "Monthly <b>food</b> budget set to <b>₹1,000</b>" in bot.telegram.messages[-1]
    )

    await bot._handle_bounded_text(telegram_message("lunch 850 rs", 81), 8001)
    assert "85% of your ₹1,000 <b>food</b> budget" in bot.telegram.messages[-1]

    await bot._handle_command(telegram_message("/expense 200 INR dinner", 82))
    assert "budget exceeded" in bot.telegram.messages[-1]

    await bot._handle_command(telegram_message("/budget", 83))
    assert "🚨" in bot.telegram.messages[-1] and "105%" in bot.telegram.messages[-1]

    await bot._handle_command(telegram_message("/budget travel 2,500", 84))
    assert "₹2,500" in bot.telegram.messages[-1]

    await bot._handle_command(telegram_message("/budget food off", 85))
    assert "Removed" in bot.telegram.messages[-1]
    with factory() as db:
        assert [row.category for row in db.query(Budget).all()] == ["travel"]

    await bot._handle_command(telegram_message("/budget nonsense", 86))
    assert "/budget food 3000" in bot.telegram.messages[-1]


@pytest.mark.asyncio
async def test_slash_expense_uses_the_owner_timezone(
    bot_and_factory, indian_owner  # noqa: F811
):
    bot, factory = bot_and_factory
    await bot._handle_command(telegram_message("/expense 99 INR chai", 90))
    with factory() as db:
        row = db.query(LedgerEntry).one()
        local_today = datetime.now(timezone.utc).astimezone(
            __import__("zoneinfo").ZoneInfo("Asia/Kolkata")
        )
        assert row.user_local_date == local_today.date()
        assert row.category == "food"

"""Deterministic parsers for the most common typed messages.

Anything matched here is handled without a model call: it is instant, costs
no AI allowance, and cannot be misread. The patterns are deliberately narrow;
anything ambiguous falls through to the assistant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

CURRENCY_WORDS = {
    "₹": "INR",
    "rs": "INR",
    "rs.": "INR",
    "rupee": "INR",
    "rupees": "INR",
    "rupay": "INR",
    "rupaye": "INR",
    "inr": "INR",
    "$": "USD",
    "usd": "USD",
    "dollar": "USD",
    "dollars": "USD",
    "€": "EUR",
    "eur": "EUR",
    "euro": "EUR",
    "euros": "EUR",
}
_CURRENCY = r"(?:₹|rs\.?|rupees?|rupay|rupaye|inr|\$|usd|dollars?|€|eur|euros?)"
_AMOUNT = r"\d{1,9}(?:,\d{2,3})*(?:\.\d{1,2})?"


@dataclass(frozen=True)
class LedgerCapture:
    direction: str
    amount: Decimal
    currency: str
    description: str


@dataclass(frozen=True)
class ReminderCapture:
    start_local: datetime
    title: str


def _amount(value: str) -> Decimal | None:
    try:
        amount = Decimal(value.replace(",", ""))
    except InvalidOperation:
        return None
    return amount if amount > 0 else None


def _currency(token: str | None, default: str | None) -> str | None:
    if token:
        return CURRENCY_WORDS.get(token.lower().rstrip("."), CURRENCY_WORDS.get(token))
    return default


def _clean_description(value: str) -> str:
    return value.strip(" .,!-").strip()


def parse_ledger(text: str, default_currency: str | None) -> LedgerCapture | None:
    """Recognise explicit spend/earn statements.

    Verb forms ("spent 200 on lunch") accept the owner's default currency.
    Bare forms ("chai 40 rs", "₹40 chai") require a currency marker so that
    "read chapter 5" is never mistaken for an expense.
    """
    lowered = " ".join(text.lower().split())
    verb = re.fullmatch(
        rf"(?:i\s+)?(?P<verb>spent|paid|earned|received|got)\s+"
        rf"(?:(?P<prefix>{_CURRENCY})\s*)?(?P<amount>{_AMOUNT})\s*"
        rf"(?P<suffix>{_CURRENCY})?\s+(?:on|for|from|at|to)\s+(?P<description>.+)",
        lowered,
    )
    if verb:
        currency = _currency(
            verb.group("prefix") or verb.group("suffix"), default_currency
        )
        amount = _amount(verb.group("amount"))
        description = _clean_description(verb.group("description"))
        if currency and amount and description:
            direction = (
                "expense" if verb.group("verb") in {"spent", "paid"} else "income"
            )
            return LedgerCapture(direction, amount, currency, description)
        return None

    trailing = re.fullmatch(
        rf"(?P<description>[a-z][a-z &'-]{{1,40}}?)\s+(?P<prefix>{_CURRENCY})?\s*"
        rf"(?P<amount>{_AMOUNT})\s*(?P<suffix>{_CURRENCY})?",
        lowered,
    )
    leading = re.fullmatch(
        rf"(?P<prefix>{_CURRENCY})?\s*(?P<amount>{_AMOUNT})\s*(?P<suffix>{_CURRENCY})?"
        rf"\s+(?:on\s+|for\s+)?(?P<description>[a-z][a-z &'-]{{1,40}})",
        lowered,
    )
    for match in (trailing, leading):
        if not match:
            continue
        marker = match.group("prefix") or match.group("suffix")
        if not marker:
            continue
        currency = _currency(marker, default_currency)
        amount = _amount(match.group("amount"))
        description = _clean_description(match.group("description"))
        if currency and amount and description:
            return LedgerCapture("expense", amount, currency, description)
    return None


CATEGORY_KEYWORDS = {
    "food": (
        "chai",
        "tea",
        "coffee",
        "samosa",
        "lunch",
        "dinner",
        "breakfast",
        "snack",
        "snacks",
        "pizza",
        "burger",
        "biryani",
        "dosa",
        "idli",
        "thali",
        "maggi",
        "momos",
        "swiggy",
        "zomato",
        "restaurant",
        "cafe",
        "canteen",
        "mess",
        "juice",
        "sweets",
        "ice cream",
        "food",
    ),
    "groceries": (
        "grocery",
        "groceries",
        "vegetables",
        "sabzi",
        "fruits",
        "milk",
        "doodh",
        "atta",
        "rice",
        "dal",
        "blinkit",
        "zepto",
        "bigbasket",
        "kirana",
    ),
    "travel": (
        "uber",
        "ola",
        "rapido",
        "auto",
        "cab",
        "taxi",
        "metro",
        "bus",
        "train",
        "petrol",
        "diesel",
        "fuel",
        "parking",
        "toll",
        "flight",
        "irctc",
    ),
    "bills": (
        "rent",
        "electricity",
        "wifi",
        "internet",
        "broadband",
        "recharge",
        "mobile",
        "data pack",
        "gas",
        "water bill",
        "emi",
        "insurance",
    ),
    "subscriptions": (
        "netflix",
        "spotify",
        "prime",
        "hotstar",
        "youtube premium",
        "subscription",
    ),
    "shopping": ("amazon", "flipkart", "myntra", "clothes", "shoes", "shopping"),
    "health": ("medicine", "pharmacy", "doctor", "gym", "hospital", "chemist"),
    "entertainment": ("movie", "cinema", "pvr", "concert", "game", "games"),
    "education": ("books", "course", "fees", "tuition", "stationery", "exam"),
}


def guess_category(description: str) -> str | None:
    """Best-effort category from common spend words; None when unsure."""
    lowered = f" {description.lower()} "
    for category, words in CATEGORY_KEYWORDS.items():
        if any(f" {word} " in lowered or f" {word}s " in lowered for word in words):
            return category
    return None


_TIME = re.compile(
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<meridiem>am|pm|a\.m\.|p\.m\.)?"
)


def _clock(value: str) -> tuple[int, int] | None:
    match = _TIME.fullmatch(value.strip())
    if not match:
        return None
    hour = int(match.group("hour"))
    minute = int(match.group("minute") or 0)
    meridiem = (match.group("meridiem") or "").replace(".", "")
    if minute > 59:
        return None
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
    elif hour > 23:
        return None
    return hour, minute


def parse_reminder(text: str, now_local: datetime) -> ReminderCapture | None:
    """Recognise one-time reminders with an unambiguous time."""
    lowered = " ".join(text.strip().split())
    lowered_cmp = lowered.lower()
    if not lowered_cmp.startswith("remind me"):
        return None

    relative = re.fullmatch(
        r"remind me (?:in (?P<n1>\d{1,3}) (?P<u1>minutes?|mins?|hours?|hrs?) to "
        r"(?P<t1>.+)|to (?P<t2>.+?) in (?P<n2>\d{1,3}) "
        r"(?P<u2>minutes?|mins?|hours?|hrs?))",
        lowered_cmp,
    )
    if relative:
        count = int(relative.group("n1") or relative.group("n2"))
        unit = relative.group("u1") or relative.group("u2")
        title_cmp = relative.group("t1") or relative.group("t2")
        if count <= 0:
            return None
        delta = (
            timedelta(hours=count)
            if unit.startswith(("h", "hr"))
            else timedelta(minutes=count)
        )
        start = (now_local + delta).replace(second=0, microsecond=0)
        return _reminder(lowered, lowered_cmp, title_cmp, start)

    absolute = re.fullmatch(
        r"remind me (?:(?P<day1>today|tomorrow) )?at (?P<time1>[\d:apm. ]+?) "
        r"(?:(?P<day2>today|tomorrow) )?to (?P<t1>.+)"
        r"|remind me (?P<day3>today|tomorrow) at (?P<time2>[\d:apm. ]+?) to (?P<t2>.+)"
        r"|remind me to (?P<t3>.+?) (?:(?P<day4>today|tomorrow) )?at "
        r"(?P<time3>[\d:apm. ]+?)(?: (?P<day5>today|tomorrow))?",
        lowered_cmp,
    )
    if not absolute:
        return None
    clock = _clock(
        absolute.group("time1") or absolute.group("time2") or absolute.group("time3")
    )
    if clock is None:
        return None
    day_word = next(
        (
            absolute.group(name)
            for name in ("day1", "day2", "day3", "day4", "day5")
            if absolute.group(name)
        ),
        None,
    )
    title_cmp = absolute.group("t1") or absolute.group("t2") or absolute.group("t3")
    start = now_local.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
    if day_word == "tomorrow":
        start += timedelta(days=1)
    elif day_word is None and start <= now_local:
        # "at 7" later than now means today; already past means tomorrow.
        start += timedelta(days=1)
    elif day_word == "today" and start <= now_local:
        return None
    return _reminder(lowered, lowered_cmp, title_cmp, start)


def _reminder(
    original: str, lowered: str, title_lowered: str, start: datetime
) -> ReminderCapture | None:
    index = lowered.find(title_lowered)
    title = (
        original[index : index + len(title_lowered)] if index >= 0 else title_lowered
    )
    title = _clean_description(title)
    if not title or len(title) > 255:
        return None
    return ReminderCapture(start_local=start, title=title[0].upper() + title[1:])


@dataclass(frozen=True)
class BudgetCapture:
    category: str
    amount: Decimal | None  # None means "remove this budget"
    currency: str | None


def parse_budget(text: str, default_currency: str | None) -> BudgetCapture | None:
    """'set food budget to 3000', 'my travel budget is ₹2000', 'remove food budget'."""
    lowered = " ".join(text.lower().split()).rstrip(".!")
    remove = re.fullmatch(
        r"(?:remove|delete|clear|stop)\s+(?:my\s+|the\s+)?(?P<cat>[a-z][a-z &]{1,30}?)"
        r"\s+budget",
        lowered,
    )
    if remove:
        return BudgetCapture(remove.group("cat").strip(), None, None)
    match = re.fullmatch(
        rf"(?:set\s+)?(?:my\s+|a\s+)?(?:monthly\s+)?(?P<cat>[a-z][a-z &]{{1,30}}?)"
        rf"\s+budget\s+(?:to\s+|of\s+|is\s+|as\s+|=\s*)?(?P<prefix>{_CURRENCY})?\s*"
        rf"(?P<amount>{_AMOUNT})\s*(?P<suffix>{_CURRENCY})?"
        rf"(?:\s+(?:a|per|every)\s+month|\s+monthly)?",
        lowered,
    )
    if not match:
        return None
    category = match.group("cat").strip()
    if category in {"my", "the", "set", "monthly"}:
        return None
    currency = _currency(
        match.group("prefix") or match.group("suffix"), default_currency
    )
    amount = _amount(match.group("amount"))
    if not currency or not amount:
        return None
    return BudgetCapture(category, amount, currency)


_EXPLICIT_NOTE = re.compile(
    r"^(?:please\s+)?(?:create|make|add|save|write|take)\s+(?:a\s+|me\s+a\s+)?"
    r"(?:new\s+)?note\s*(?:that\s+says|saying|which\s+says|:|-)\s*(?P<body>.+)$"
    r"|^note\s*:\s*(?P<body2>.+)$",
    re.IGNORECASE | re.DOTALL,
)


def parse_explicit_note(text: str) -> str | None:
    """Return the verbatim body of an explicit "create a note that says" request."""
    match = _EXPLICIT_NOTE.match(text.strip())
    if not match:
        return None
    body = (match.group("body") or match.group("body2") or "").strip().strip("\"'“”")
    return body or None


GREETINGS = {
    "hi",
    "hii",
    "hey",
    "hello",
    "helo",
    "namaste",
    "good morning",
    "good afternoon",
    "good evening",
    "gm",
}
THANKS = {"thanks", "thank you", "thx", "ty", "thanks a lot", "thank u", "dhanyavaad"}


def canned_reply(text: str, first_name: str) -> str | None:
    normalized = re.sub(r"[!.?,🙏👋😊]+", "", " ".join(text.lower().split())).strip()
    if normalized in GREETINGS:
        return (
            f"Hi {first_name}! What should I note down? You can say things like "
            "<i>“spent 200 on lunch”</i> or <i>“remind me at 6 pm to call Ravi”</i>."
        )
    if normalized in THANKS:
        return "Anytime! 🙌"
    return None

"""Hand-built customer stories for the transaction rules.

Each scenario is a customer with 30 days of ordinary history, produced by the
same generator code as the evaluation dataset, followed by the transactions the
story is about. Everything is seeded, so every run scores identically.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.detection import assess_all
from app.generator import _legit_history, _txn
from app.models import Category, RiskAssessment, Transaction, UserProfile

HISTORY_DAYS = 30
# Scenarios use fixed dates of their own, so they read the same on any day.
HISTORY_START = datetime(2025, 1, 1)
DAY = HISTORY_START + timedelta(days=HISTORY_DAYS)  # the scenario day, after the history

ATLANTA = ("Atlanta", "GA", 33.7490, -84.3880)
DENVER = ("Denver", "CO", 39.7392, -104.9903)
SEATTLE = ("Seattle", "WA", 47.6062, -122.3321)
PHILADELPHIA = ("Philadelphia", "PA", 39.9526, -75.1652)
MIAMI = ("Miami", "FL", 25.7617, -80.1918)

EVERYDAY = [Category.GROCERIES, Category.RESTAURANTS, Category.GAS, Category.RETAIL, Category.TRAVEL]


def profile(
    user_id: str = "user_900",
    avg: float = 70.0,
    std: float = 28.0,
    categories: list[Category] = EVERYDAY,
    home: tuple = ATLANTA,
) -> UserProfile:
    city, state, lat, lon = home
    return UserProfile(
        user_id=user_id,
        home_city=city,
        home_state=state,
        home_latitude=lat,
        home_longitude=lon,
        avg_amount=avg,
        std_amount=std,
        typical_categories=categories,
        active_hour_start=7,
        active_hour_end=22,
    )


def at(hour: int, minute: int = 0, days: int = 0) -> datetime:
    return DAY + timedelta(days=days, hours=hour, minutes=minute)


def spend(customer: UserProfile, amount: float, category: Category, when: datetime,
          merchant: str = "Merchant", place: tuple = ATLANTA) -> Transaction:
    city, state, lat, lon = place
    return _txn(customer, amount, merchant, category, when, city, state, lat, lon, False)


@dataclass
class Result:
    transaction: Transaction
    assessment: RiskAssessment

    @property
    def score(self) -> float:
        return self.assessment.risk_score

    @property
    def rules(self) -> list[str]:
        return [f.rule for f in self.assessment.flags]


def run(customer: UserProfile, story: list[Transaction], seed: int = 7, rules=None) -> list[Result]:
    """Score ``story`` after 30 days of the customer's ordinary history."""
    history = _legit_history(random.Random(seed), customer, HISTORY_DAYS, 2.5, HISTORY_START)
    everything = history + story
    for i, t in enumerate(everything):
        everything[i] = t.model_copy(update={"transaction_id": f"txn_{i:06d}"})
    kwargs = {} if rules is None else {"rules": rules}
    scored = assess_all(everything, [customer], **kwargs)
    return [Result(t, a) for t, a in zip(everything[len(history):], scored[len(history):])]


# --- The scenarios -----------------------------------------------------------------------


def legit_electronics_regular_buyer(rules=None) -> list[Result]:
    """A customer who buys electronics and spends a few hundred dollars at a time
    buys a $1,200 laptop at home, mid-morning."""
    buyer = profile(avg=260.0, std=180.0, categories=EVERYDAY + [Category.ELECTRONICS])
    return run(buyer, [spend(buyer, 1200.00, Category.ELECTRONICS, at(10, 30), "Best Buy")], rules=rules)


def electronics_from_a_low_spender(rules=None) -> list[Result]:
    """The same $1,200 laptop from a customer who averages $70 and never buys electronics."""
    customer = profile()
    return run(customer, [spend(customer, 1200.00, Category.ELECTRONICS, at(10, 30), "Best Buy")], rules=rules)


def legit_trip(rules=None) -> list[Result]:
    """Breakfast at home, a flight to Denver (about 1,200 miles, 5.5 hours later),
    then lunch, a hotel and dinner there at ordinary prices."""
    customer = profile()
    return run(customer, [
        spend(customer, 14.85, Category.RESTAURANTS, at(7, 30), "Airport Cafe"),
        spend(customer, 38.40, Category.RESTAURANTS, at(13, 0), "Denver Bistro", DENVER),
        spend(customer, 126.20, Category.TRAVEL, at(15, 30), "Marriott", DENVER),
        spend(customer, 52.75, Category.RESTAURANTS, at(19, 45), "Local Grill", DENVER),
    ], rules=rules)


def slow_gift_card_drain(rules=None) -> list[Result]:
    """$60 gift cards every two hours, through the day, at home."""
    customer = profile()
    story = [spend(customer, 60.00, Category.GIFT_CARDS, at(8 + 2 * i), "GiftCardMall") for i in range(7)]
    return run(customer, story, rules=rules)


def account_takeover(rules=None) -> list[Result]:
    """Ordinary amounts in categories the customer never uses, within a few hours."""
    customer = profile()
    return run(customer, [
        spend(customer, 89.99, Category.ELECTRONICS, at(14, 5), "Micro Center"),
        spend(customer, 74.50, Category.JEWELRY, at(15, 20), "Zales"),
        spend(customer, 95.00, Category.ENTERTAINMENT, at(16, 40), "Ticketmaster"),
        spend(customer, 68.25, Category.ELECTRONICS, at(17, 10), "B&H Photo"),
    ], rules=rules)


def card_testing(rules=None) -> list[Result]:
    """Four charges under $10 within 20 minutes, at 3 a.m."""
    customer = profile()
    amounts = [1.00, 4.37, 2.15, 8.99]
    return run(customer, [
        spend(customer, amount, Category.RETAIL, at(3, 2 + 6 * i), "Digital Goods Store") for i, amount in enumerate(amounts)
    ], rules=rules)


def impossible_travel(rules=None) -> list[Result]:
    """A purchase at home, then one in Seattle (about 2,200 miles) an hour later."""
    customer = profile()
    return run(customer, [
        spend(customer, 46.10, Category.GROCERIES, at(12, 0), "Kroger"),
        spend(customer, 71.30, Category.RETAIL, at(13, 0), "Target", SEATTLE),
    ], rules=rules)


# --- A modest spender's ordinary large purchases --------------------------------------------


def philadelphia_customer() -> UserProfile:
    """Averages $45, on groceries, restaurants and gas only."""
    return profile(
        user_id="user_901",
        avg=45.0,
        std=18.0,
        categories=[Category.GROCERIES, Category.RESTAURANTS, Category.GAS],
        home=PHILADELPHIA,
    )


def philadelphia_electronics(rules=None) -> list[Result]:
    """A $1,200 laptop at home, in the early afternoon."""
    customer = philadelphia_customer()
    return run(customer, [
        spend(customer, 1200.00, Category.ELECTRONICS, at(13, 0), "Best Buy", PHILADELPHIA)
    ], rules=rules)


def philadelphia_trip(rules=None) -> list[Result]:
    """A $340 flight booked at home, then a $410 Miami hotel two days later."""
    customer = philadelphia_customer()
    return run(customer, [
        spend(customer, 340.00, Category.TRAVEL, at(10, 0), "Delta Air Lines", PHILADELPHIA),
        spend(customer, 410.00, Category.TRAVEL, at(15, 0, days=2), "Marriott", MIAMI),
    ], rules=rules)


def philadelphia_utilities(rules=None) -> list[Result]:
    """A $1,000 utilities payment at home, mid-morning."""
    customer = philadelphia_customer()
    return run(customer, [
        spend(customer, 1000.00, Category.UTILITIES, at(11, 0), "Electric Co-op", PHILADELPHIA)
    ], rules=rules)


SCENARIOS = {
    "legit $1,200 electronics (regular buyer)": legit_electronics_regular_buyer,
    "$1,200 electronics (low spender)": electronics_from_a_low_spender,
    "legit trip": legit_trip,
    "slow gift-card drain": slow_gift_card_drain,
    "account takeover": account_takeover,
    "card testing": card_testing,
    "impossible travel": impossible_travel,
    "Philadelphia: $1,200 electronics": philadelphia_electronics,
    "Philadelphia: flight then Miami hotel": philadelphia_trip,
    "Philadelphia: $1,000 utilities": philadelphia_utilities,
}

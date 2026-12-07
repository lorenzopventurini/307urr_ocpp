from datetime import date, datetime, timedelta, timezone

import pytest

from ocpp_garage.adapters.easee.client import EaseeClient
from ocpp_garage.billing.engine import BillingEngine
from ocpp_garage.tariff.flat import FlatRateTariffProvider


def _hours(start: datetime, end: datetime):
    t = start
    while t < end:
        yield t
        t += timedelta(hours=1)


class FakeUsageClient(EaseeClient):
    """
    Answers /usage/hourly the way Easee does: `to` is EXCLUSIVE, at most 7 days,
    one bucket per hour. Every hour carries 1 kWh unless set in `energy`.
    """

    def __init__(self, energy: dict[str, float] | None = None):  # no HTTP client
        self.energy = energy or {}
        self.requests: list[tuple[str, str]] = []

    def get_charger_usage(self, serial, from_, to):
        start = datetime.fromisoformat(from_).replace(tzinfo=timezone.utc)
        end = datetime.fromisoformat(to).replace(tzinfo=timezone.utc)
        assert end - start <= timedelta(days=7), "Easee rejects more than 7 days"
        self.requests.append((from_, to))
        return [
            {"from": h.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "totalEnergy": self.energy.get(h.strftime("%Y-%m-%dT%H:%M:%SZ"), 1.0)}
            for h in _hours(start, end)
        ]


# ------------------------------------------------------------------ month coverage

@pytest.mark.parametrize(
    "year, month, days",
    [(2026, 7, 31), (2026, 11, 30), (2026, 2, 28), (2028, 2, 29), (2026, 12, 31)],
)
def test_month_fetch_covers_every_hour_exactly_once(year, month, days):
    buckets = FakeUsageClient().get_charger_usage_month("X", year, month)
    hours = [b["from"] for b in buckets]
    assert len(hours) == days * 24 == len(set(hours))
    assert hours[0] == f"{year}-{month:02d}-01T00:00:00Z"
    assert hours[-1] == f"{year}-{month:02d}-{days:02d}T23:00:00Z"


def test_month_fetch_chunks_tile_without_gaps():
    client = FakeUsageClient()
    client.get_charger_usage_month("X", 2026, 7)
    # Each request ends exactly where the next begins; the last ends on 1 August.
    assert client.requests == [
        ("2026-07-01", "2026-07-08"), ("2026-07-08", "2026-07-15"),
        ("2026-07-15", "2026-07-22"), ("2026-07-22", "2026-07-29"),
        ("2026-07-29", "2026-08-01"),
    ]


def test_buckets_outside_the_month_are_dropped():
    class Overlapping(FakeUsageClient):
        def get_charger_usage(self, serial, from_, to):
            # Misbehave: also return the hour before and the hour at `to`.
            b = super().get_charger_usage(serial, from_, to)
            return [{"from": f"{from_}T00:00:00Z", "totalEnergy": 1.0}, *b,
                    {"from": f"{to}T00:00:00Z", "totalEnergy": 1.0}]

    buckets = Overlapping().get_charger_usage_month("X", 2026, 11)
    hours = [b["from"] for b in buckets]
    assert len(hours) == 720 == len(set(hours))
    assert all(h.startswith("2026-11-") for h in hours)


# ------------------------------------------------------------------ household start date

def _bill(client, year, month, billable_from=None):
    engine = BillingEngine(client, FlatRateTariffProvider(pence_per_kwh=25.0, interval_minutes=60))
    return engine.generate_bill("X", "Tenant", "Addr", year, month, billable_from=billable_from)


def test_whole_month_billed_without_start_date():
    bill = _bill(FakeUsageClient(), 2026, 11)
    assert bill.total_kwh == 720
    assert bill.excluded_kwh == 0
    assert bill.period_label == "November 2026"


def test_usage_before_start_date_is_excluded_in_winter():
    # GMT: 12 December local midnight is 00:00 UTC.
    bill = _bill(FakeUsageClient(), 2026, 12, billable_from=date(2026, 12, 12))
    assert bill.excluded_kwh == 11 * 24
    assert bill.total_kwh == 20 * 24
    assert bill.lines[0].interval_start_utc == datetime(2026, 12, 12, tzinfo=timezone.utc)
    assert bill.period_label == "December 2026 (from 12 December)"


def test_start_date_uses_uk_local_midnight_in_summer():
    # BST: 12 July local midnight is 23:00 UTC on 11 July, which belongs to the tenant.
    bill = _bill(FakeUsageClient(), 2026, 7, billable_from=date(2026, 7, 12))
    assert bill.lines[0].interval_start_utc == datetime(2026, 7, 11, 23, tzinfo=timezone.utc)
    assert bill.excluded_kwh == 11 * 24 - 1


def test_start_date_before_the_month_bills_it_all():
    bill = _bill(FakeUsageClient(), 2026, 11, billable_from=date(2026, 6, 1))
    assert bill.total_kwh == 720 and bill.excluded_kwh == 0
    assert bill.period_label == "November 2026"


def test_installer_test_charge_before_start_date_is_not_billed():
    energy = {"2026-12-03T10:00:00Z": 6.5}          # commissioning test
    client = FakeUsageClient(energy)
    client.energy = {**{h: 0.0 for h in _all_hours(2026, 12)}, **energy,
                     "2026-12-15T19:00:00Z": 7.2}   # the tenant's first charge
    bill = _bill(client, 2026, 12, billable_from=date(2026, 12, 12))
    assert bill.total_kwh == pytest.approx(7.2)
    assert bill.excluded_kwh == pytest.approx(6.5)


def _all_hours(year, month):
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    end = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=timezone.utc)
    return [h.strftime("%Y-%m-%dT%H:%M:%SZ") for h in _hours(start, end)]

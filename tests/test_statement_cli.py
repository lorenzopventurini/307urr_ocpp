from datetime import date
from types import SimpleNamespace

import pytest

from ocpp_garage import statement_cli as cli
from ocpp_garage.statement_cli import StatementError


@pytest.mark.parametrize(
    "today, expected",
    [
        (date(2026, 10, 2), (2026, 9)),
        (date(2026, 10, 31), (2026, 9)),
        (date(2027, 1, 2), (2026, 12)),   # year boundary
        (date(2028, 3, 1), (2028, 2)),    # leap year
    ],
)
def test_previous_month(today, expected):
    assert cli.previous_month(today) == expected


def test_previous_month_and_explicit_period_conflict():
    args = cli._parse_args(["2026-07", "--previous-month"])
    with pytest.raises(StatementError, match="not both"):
        cli._resolve_period(args)


@pytest.mark.parametrize("argv", [["2026-07"], ["2026", "7"], ["2026/07"]])
def test_period_forms(argv):
    assert cli._resolve_period(cli._parse_args(argv)) == (2026, 7)


def _settings(**overrides):
    base = dict(
        smtp_host="smtp.example.com", smtp_username="u@example.com", smtp_password="pw",
        statement_test_recipient="",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


SITE = SimpleNamespace(landlord_email="mgmt@example.com")
HOUSEHOLD = SimpleNamespace(tenant_email="tenant@example.com")


def test_email_misconfiguration_fails_before_any_work():
    with pytest.raises(StatementError, match="SMTP_HOST, SMTP_PASSWORD"):
        cli.prepare_email(_settings(smtp_host="", smtp_password=""), SITE, HOUSEHOLD)


def test_prepare_email_honours_test_recipient():
    deliveries = cli.prepare_email(
        _settings(statement_test_recipient="me@example.com"), SITE, HOUSEHOLD
    )
    assert all(d.to == ["me@example.com"] and d.test_mode for d in deliveries)


def test_names_redacted_only_in_ci(monkeypatch):
    monkeypatch.setattr(cli, "IN_CI", True)
    assert cli._redact("Jane Smith") == "(redacted)"
    monkeypatch.setattr(cli, "IN_CI", False)
    assert cli._redact("Jane Smith") == "Jane Smith"


# ------------------------------------------------------------------ several chargers

from ocpp_garage.households import Household, SiteConfig  # noqa: E402


def _household(serial, start):
    return Household(serial, "Bay", "Tenant " + serial, "Addr", f"{serial}@example.com", start)


def _site(*households):
    return SiteConfig("Mgmt", "Addr", {h.charger_serial: h for h in households})


BAY10 = _household("ECL28GR3", date(2026, 6, 1))
BAY13 = _household("ECK4ZKG4", date(2026, 12, 12))


def test_every_configured_charger_is_billed():
    selected = cli.select_households(_site(BAY10, BAY13), None, 2026, 12)
    assert [h.charger_serial for h in selected] == ["ECL28GR3", "ECK4ZKG4"]


def test_household_starting_after_the_month_is_skipped():
    selected = cli.select_households(_site(BAY10, BAY13), None, 2026, 11)
    assert [h.charger_serial for h in selected] == ["ECL28GR3"]


def test_single_charger_can_be_chosen():
    selected = cli.select_households(_site(BAY10, BAY13), "ECK4ZKG4", 2026, 12)
    assert [h.charger_serial for h in selected] == ["ECK4ZKG4"]
    with pytest.raises(StatementError, match="not found"):
        cli.select_households(_site(BAY10), "NOPE1234", 2026, 12)


class _FakeAccount:
    """The Easee account: a site with chargers, and each charger's monthly kWh."""

    usage: dict[str, float] = {}

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_sites(self):
        return [{"id": 1}]

    def get_site(self, site_id):
        return {"circuits": [{"chargers": [{"id": s} for s in self.usage]}]}

    def get_charger_usage_month(self, serial, year, month):
        return [{"from": "x", "totalEnergy": self.usage[serial]}]


@pytest.fixture
def account(monkeypatch):
    import ocpp_garage.adapters.easee.client as client_module
    monkeypatch.setattr(client_module, "EaseeClient", _FakeAccount)
    return _FakeAccount


SETTINGS = SimpleNamespace(easee_username="u", easee_password="p")


def test_unconfigured_charger_with_usage_stops_everything(account):
    account.usage = {"ECL28GR3": 300.0, "ECK4ZKG4": 12.5}
    with pytest.raises(StatementError, match=r"(?s)ECK4ZKG4 \(12.500 kWh\).*Nothing was sent"):
        cli.check_all_chargers_configured(SETTINGS, _site(BAY10), 2026, 12)


def test_unconfigured_charger_without_usage_is_only_noted(account, capsys):
    account.usage = {"ECL28GR3": 300.0, "ECK4ZKG4": 0.0}
    cli.check_all_chargers_configured(SETTINGS, _site(BAY10), 2026, 12)
    assert "ECK4ZKG4 is not in households.toml" in capsys.readouterr().out


def test_one_failing_charger_does_not_stop_the_others(monkeypatch, tmp_path, capsys):
    site = _site(BAY10, BAY13)
    monkeypatch.setattr(cli, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(cli, "_bootstrap_env", lambda base: None)
    monkeypatch.setattr(cli, "_load_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(cli, "load_site", lambda base: site)
    monkeypatch.setattr(cli, "check_all_chargers_configured", lambda *a: None)

    billed = []

    def fake_generate(year, month, base, settings, site, household):
        if household.charger_serial == "ECL28GR3":
            raise StatementError("Easee returned an error")
        billed.append(household.charger_serial)

    monkeypatch.setattr(cli, "generate", fake_generate)

    assert cli.main(["2026-12"]) == 1
    assert billed == ["ECK4ZKG4"]
    assert "FAILED for charger(s): ECL28GR3" in capsys.readouterr().err

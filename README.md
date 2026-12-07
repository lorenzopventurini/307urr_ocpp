# ocpp-garage

EV charging DLM and per-household billing backend for a UK apartment block.

## Setup

### 1. Install Python ≥ 3.11

Recommended: [uv](https://docs.astral.sh/uv/getting-started/installation/) (fast, modern Python package manager)

```powershell
# Install uv on Windows
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

### 2. Install dependencies

```powershell
uv sync
```

### 3. Configure credentials

```powershell
copy .env.example .env
# Edit .env — already populated for this site
```

### 4. Discover Easee site structure

```powershell
uv run python scripts/discover_easee.py
```

This prints the full site/circuit/charger hierarchy and available data fields,
which informs the database schema and meter sampling strategy.

## Generating a statement

```powershell
uv run python scripts/generate_statement.py            # prompts for the month
uv run python scripts/generate_statement.py 2026-07    # or name it directly
uv run python scripts/generate_statement.py 2026 7
```

Writes `statements/<charger>_<YYYY>_<MM>.pdf`, one per charger in
`households.toml`; `--charger SERIAL` limits it to one. With no argument it
offers the current month, or the previous one during the first days of a new
month.

Each household is billed from its `assigned_from` date (midnight UK time), so
usage before a tenant started, such as installer tests, isn't charged to them.
Before billing, the run checks every charger on the Easee account: one with
usage that isn't in `households.toml` stops the run before anything is sent.

Add `--email` to email it to the tenant (`tenant_email` in `households.toml`)
and, as a separate email worded as a copy, to the management company
(`landlord_email`). Questions are directed to `support_email`, which is also the
Reply-To address. `--previous-month` bills the last complete calendar month, as
the scheduled run does.

## Automated monthly email

A GitHub Actions workflow generates and emails the previous month's statement at
06:17 UTC on the 2nd of each month.

It runs from a **separate private repository** containing only
[deploy/github-actions/monthly-statement.yml](deploy/github-actions/monthly-statement.yml),
which checks out this public repo's code at run time. The billing logic stays
publicly auditable (each run logs the commit it billed with); the logs, PDFs and
credentials stay private. A fork won't do: GitHub keeps forks of public repos
public.

### One-time setup

1. **Sending mailbox.** Create a new Gmail account for statements, turn on
   2-Step Verification, then create an app password at
   <https://myaccount.google.com/apppasswords>. Gmail signs its mail (SPF, DKIM
   and DMARC all pass), which is what keeps it out of spam folders.
2. **Private repo.** Create one, e.g. `307urr-statements` (private), and add the
   workflow file at `.github/workflows/monthly-statement.yml`.
3. **Secrets** (Settings → Secrets and variables → Actions → *Secrets*):

   | Secret | Value |
   |---|---|
   | `EASEE_USERNAME`, `EASEE_PASSWORD`, `EASEE_CHARGER_SERIAL` | as in `.env` |
   | `HOUSEHOLDS_TOML` | the entire contents of `households.toml` |
   | `SMTP_USERNAME` | the new Gmail address |
   | `SMTP_PASSWORD` | the 16-character app password |

4. **Variables** (same page → *Variables*):

   | Variable | Value |
   |---|---|
   | `SMTP_HOST` | `smtp.gmail.com` |
   | `TARIFF_FLAT_PRICE_PENCE` | `25.0` |
   | `TARIFF_INTERVAL_MINUTES` | `60` |
   | `STATEMENT_TEST_RECIPIENT` | your own address; keep it set |
   | `LIVE` | `true` once going live (see below) |
   | `EMAIL_FROM_NAME` | optional, display name on the email |
   | `EMAIL_REPLY_TO` | optional, overrides `support_email` as the Reply-To |
   | `CODE_REF` | optional, tag or commit of this repo to bill with (default `main`) |

5. **Test.** Actions → *Monthly EV charging statement* → *Run workflow*, with
   delivery `test`. Both versions (tenant statement and management copy) go
   **only** to `STATEMENT_TEST_RECIPIENT`, marked `[TEST]` and listing who each
   would have gone to. In Gmail, open one, choose *Show original*, and check
   SPF, DKIM and DMARC all say `PASS`.
6. **Go live.** Add `tenant_email`, `landlord_email` and `support_email` to
   `households.toml`, update the `HOUSEHOLDS_TOML` secret, then set the `LIVE`
   variable to `true`.

### Who receives it

Scheduled runs send the tenant their statement and the management company a
copy (two separate emails) when `LIVE` is `true`, and send both to the test
address otherwise. Manual runs have a *delivery*
option: `test` (the default) or `production`. Manual runs also take several
months at once (`2026-07, 2026-08`) for catching up after an outage; the list
is checked before anything is sent. A *charger* option sends for one charger
only, so one household's statement can be resent without resending everyone's.
The private repo's README covers outages, backlogs, adding a household and
avoiding duplicate sends.

If a run fails, GitHub emails the repository owner. Each run also keeps a copy
of the PDFs as a downloadable artifact for 90 days. Re-running a workflow sends
the email again.

## Charging reminder

If a car is plugged in but hasn't started charging, the tenant gets an email.
[deploy/github-actions/charge-reminder.yml](deploy/github-actions/charge-reminder.yml)
runs at 41 minutes past each hour from midday to midnight, London time. Add it
to the private repo next to the monthly statement workflow. GitHub's own
schedule proved too unreliable for hourly runs, so an outside scheduler
(cron-job.org) starts each run through GitHub's API, and GitHub's schedule is
kept only as an every-3-hours backup. The private repo's README has the setup. It uses the same
secrets and variables and needs no new ones. It checks out the
`charging_notifications` branch rather than `main` (set the `REMINDER_CODE_REF`
variable to change this), so the statement workflow is unaffected.

A reminder goes out when the charger has been in one of these states for over
an hour and the session has delivered no energy (less than 0.1 kWh):

| Easee op mode | Meaning | Reminder |
|---|---|---|
| 2 Awaiting Start | charger has not started supplying power | yes |
| 6 Ready to Charge | charger offering power, car not taking it | yes |
| 7 Awaiting Authentication | charge needs authorising (app or key tag) | yes |
| 4 Completed | car has finished or paused itself | no |
| 0, 1, 3, 5, 8 | offline, no car, charging, error, de-authenticating | no |

There is also no reminder when the charger itself is holding off on purpose
(reason-for-no-current 6, 54 or 76: Easee's own schedule, or its "fully
charged" queue). A timer set in the car can't be seen through Easee, so the email
says to ignore it if charging later was intended. Because the check runs
hourly, the email arrives between one and two hours after plugging in.

The tenant gets one email per plug-in. A record of the plug-ins already
reminded is kept in the Actions cache, with separate copies for test and
production. Scheduled runs follow `LIVE` as the statement workflow does, and
manual runs default to `test`. To try it locally (this reports only and sends
nothing):

```powershell
uv run python scripts/charge_reminder.py
```

## Standalone Windows build

For an end user with no Python installed, the same tool builds into a single
executable:

```powershell
.\scripts\build_exe.ps1
```

This produces `dist\EV-Statement-Package\` containing `EV-Statement.exe`, a copy
of `.env` and `households.toml`, and an empty `statements\` folder. Hand over the
whole folder — the exe reads its configuration from its own directory, so the
tariff or tenant details can be changed by editing those files, with no rebuild.

The end user double-clicks the exe and enters a month as `YYYY-MM`.

Two things the build depends on, both enforced in `statement.spec`:

- **Config is never bundled into the exe.** A PyInstaller archive is not
  encrypted and is trivially extractable, so shipping `.env` inside it would
  hand over the Easee account password. The package folder holds credentials
  and tenant personal data — treat it accordingly.
- **Anaconda's OpenSSL DLLs are copied in explicitly.** They live in
  `Library\bin`, where PyInstaller's dependency scan cannot see them; without
  them the build succeeds but dies on the first HTTPS call to Easee.

Building requires `pyinstaller`, and Anaconda's obsolete `pathlib` backport
must be removed first (`pip uninstall pathlib`) — PyInstaller refuses to run
while it is installed.

## Project structure

```
src/ocpp_garage/
  config.py               # settings from .env
  adapters/
    base.py               # vendor-neutral ChargerAdapter interface
    easee/                # Easee Cloud implementation (active)
    ocpp/                 # future: OCPP 1.6J CSMS (stub)
  billing/                # billing engine (coming next)
  tariff/                 # tariff providers (flat → Agile)
  dlm/                    # dynamic load management
  models/                 # SQLAlchemy ORM models
  statement_cli.py        # statement tool (shared by script, .exe and CI)
  charge_reminder.py      # "plugged in but not charging" reminder email
  billing/mailer.py       # statement email: recipients, message, SMTP
scripts/
  discover_easee.py       # one-off: explore live API structure
  generate_statement.py   # entry point, also the frozen build's entry point
  charge_reminder.py      # entry point for the hourly reminder
  build_exe.ps1           # builds the standalone Windows package
statement.spec            # PyInstaller build definition
deploy/github-actions/    # scheduled workflow, for the private ops repo
tests/                    # pytest suite
```

## See also
- [SPECIFICATION.md](SPECIFICATION.md) — full system specification

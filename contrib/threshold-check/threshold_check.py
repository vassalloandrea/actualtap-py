"""Daily check: does an account hold enough cash for the money set aside on it?

    spendable = account balance - sum(reserved category balances)

Sends a Telegram message only when something needs doing. Each check has a
name, which opens its message:
- [saldo] spendable < 0: top up the account
- [tetto] the cap category reaches its threshold: move part of it elsewhere
- [fine-mese] on the last day of the month, a category in any budget is over the
  threshold written in its note ("Threshold: 1,000" on its own line): move
  the excess to another category
- the check itself fails

Runs inside the actualtap-py container, which already has actualpy and the
Actual credentials. Every personal value comes from checks.env (see
checks.env.sample).
"""

import collections
import datetime
import json
import math
import re
import sys
import traceback
import urllib.parse
import urllib.request
from decimal import Decimal

ENV_FILE = "/config/checks/checks.env"


def load_env(path):
    env = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def notify(env, text):
    data = urllib.parse.urlencode({"chat_id": env["TELEGRAM_CHAT_ID"], "text": text}).encode()
    url = f"https://api.telegram.org/bot{env['TELEGRAM_BOT_TOKEN']}/sendMessage"
    with urllib.request.urlopen(url, data=data, timeout=20) as r:
        if json.load(r).get("ok") is not True:
            raise RuntimeError("Telegram did not accept the message")


def eur(v):
    return f"{v:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def envelope_balances(s, month):
    """Category balances as Actual's envelope budget shows them for `month` (YYYYMM).

    actualpy's get_accumulated_budgeted_balance only counts transactions that
    carry the category's current id. Transactions of categories merged into
    another one keep their old id and are resolved through category_mapping,
    so it misses them. Only on-budget accounts count, and a negative balance
    resets to zero the next month unless carryover is set.
    """
    from sqlalchemy import text

    mapping = dict(s.execute(text("select id, transferId from category_mapping")).fetchall())
    spent = collections.defaultdict(lambda: collections.defaultdict(int))
    rows = s.execute(
        text(
            "select t.category, t.date, t.amount from transactions t join accounts a on a.id = t.acct "
            "where t.tombstone = 0 and t.isParent = 0 and a.offbudget = 0 and a.tombstone = 0 "
            "and t.category is not null"
        )
    )
    for cat, date, amount in rows:
        spent[mapping.get(cat, cat)][date // 100] += amount
    budgets = collections.defaultdict(dict)
    for cat, m, amount, carryover in s.execute(text("select category, month, amount, carryover from zero_budgets")):
        # Merging a category already adds its budget to the target, so the rows
        # it leaves behind must not count again, nor replace the target's.
        if mapping.get(cat, cat) == cat:
            budgets[cat][m] = (amount or 0, carryover or 0)

    first = min([m for b in budgets.values() for m in b] + [m for sp in spent.values() for m in sp] + [month])
    months, (y, mm) = [], divmod(first, 100)
    while y * 100 + mm <= month:
        months.append(y * 100 + mm)
        y, mm = (y + 1, 1) if mm == 12 else (y, mm + 1)

    balances = {}
    for cat in set(budgets) | set(spent):
        balance = 0
        for m in months:
            amount, carryover = budgets[cat].get(m, (0, 0))
            balance += amount + spent[cat].get(m, 0)
            if m != month and balance < 0 and not carryover:
                balance = 0
        balances[cat] = Decimal(balance) / 100
    return balances


def this_month():
    today = datetime.date.today()
    return today.year * 100 + today.month


def open_budget(budget):
    sys.path.insert(0, "/app")
    from actual import Actual
    from core.config import settings

    return Actual(
        base_url=settings.actual_url,
        password=settings.actual_password,
        encryption_password=settings.actual_encryption_password,
        file=budget.name_or_sync_id,
    )


def all_budgets():
    sys.path.insert(0, "/app")
    from core.config import settings

    return settings.budgets


def parse_amount(raw):
    """1.000 / 1,000 / 1.000,50 / 1,000.50 -> Decimal. A separator followed by
    one or two digits at the end is the decimal one; the others group thousands."""
    raw = re.sub(r"[^\d.,]", "", raw)
    m = re.match(r"^(.*?)[.,](\d{1,2})$", raw)
    whole, cents = (m.group(1), m.group(2)) if m else (raw, "0")
    return Decimal(re.sub(r"[.,]", "", whole) or "0") + Decimal(cents) / 10 ** len(cents)


def note_thresholds(label):
    """Categories, in every budget, whose balance is above the threshold in their note."""
    from sqlalchemy import text

    pattern = re.compile(rf"^\s*{re.escape(label)}\s*:\s*([\d.,]+)", re.I | re.M)
    over = []
    for budget in all_budgets():
        with open_budget(budget) as actual:
            s = actual.session
            budget_name = getattr(getattr(actual, "_file", None), "name", None) or budget.name_or_sync_id
            balances = envelope_balances(s, this_month())
            rows = s.execute(
                text(
                    "select c.id, c.name, n.note from categories c join notes n on n.id = c.id "
                    "where c.tombstone = 0 and c.hidden = 0"
                )
            )
            for cid, name, note in rows:
                m = pattern.search(note or "")
                if not m:
                    continue
                threshold = parse_amount(m.group(1))
                balance = balances.get(cid, Decimal(0))
                if threshold > 0 and balance > threshold:
                    over.append((f"{budget.name_or_sync_id}:{cid}", budget_name, name, balance, threshold))
    return over


def read_balances(account_name, category_names):
    from actual.queries import get_accounts, get_categories

    default = next(b for b in all_budgets() if getattr(b, "default", False))
    with open_budget(default) as actual:
        s = actual.session
        account = next(a for a in get_accounts(s) if a.name == account_name and not a.closed)
        cats = {c.name: c for c in get_categories(s)}
        all_balances = envelope_balances(s, this_month())
        balances = {n: all_balances.get(cats[n].id, Decimal(0)) for n in category_names}
        return Decimal(str(account.balance)), balances


def main():
    env = load_env(ENV_FILE)
    dry_run = "--dry-run" in sys.argv
    try:
        account_name = env["CHECK_ACCOUNT"]
        reserved = [c.strip() for c in env["RESERVED_CATEGORIES"].split(",") if c.strip()]
        cap_category = env.get("CAP_CATEGORY", "")
        cap_threshold = Decimal(env.get("CAP_THRESHOLD", "0") or "0")
        cap_hint = env.get("CAP_HINT", "")

        names = reserved + ([cap_category] if cap_category and cap_category not in reserved else [])
        balance, cats = read_balances(account_name, names)
        # An overspent category reserves nothing: it must not lower the reserve.
        reserved_total = sum(max(cats[n], Decimal(0)) for n in reserved)
        spendable = balance - reserved_total
        print(f"{account_name} {balance} - reserved {reserved_total} = spendable {spendable}")

        messages = []
        if spendable < 0:
            topup = math.ceil(-spendable / 10) * 10
            details = "\n".join(f"{n} {eur(cats[n])}" for n in reserved)
            messages.append(
                f"[saldo] {account_name} sotto soglia di {eur(-spendable)}.\n"
                f"Fai un bonifico su {account_name} di almeno {eur(Decimal(topup))}.\n\n"
                f"Saldo {account_name} {eur(balance)}\n{details}"
            )
        if cap_category and cap_threshold > 0 and cats[cap_category] >= cap_threshold:
            messages.append(
                f"[tetto] {cap_category} a {eur(cats[cap_category])}, oltre la soglia di {eur(cap_threshold)}.\n"
                + (cap_hint or f"Sposta {eur(cap_threshold)} fuori da {account_name}.")
            )

        # Note thresholds: checked on the last day of the month only, when
        # what is left over can move. --month-end forces it on any day.
        # NOTE_THRESHOLD_LABEL= turns it off.
        label = env.get("NOTE_THRESHOLD_LABEL", "Threshold")
        today = datetime.date.today()
        month_end = (today + datetime.timedelta(days=1)).month != today.month
        if label and (month_end or "--month-end" in sys.argv):
            over = note_thresholds(label)
            if over:
                lines = "\n".join(
                    f"- {name} ({budget_name}): {eur(bal)}, soglia {eur(limit)}, sposta {eur(bal - limit)}"
                    for _, budget_name, name, bal, limit in over
                )
                messages.append(f"[fine-mese] Categorie oltre soglia. Puoi spostare l'eccesso:\n{lines}")

        for m in messages:
            print(m)
            if not dry_run:
                notify(env, m)
    except Exception:
        tb = traceback.format_exc()
        print(tb, file=sys.stderr)
        if not dry_run:
            notify(env, "Controllo soglia fallito:\n" + tb[-1500:])
        sys.exit(1)


if __name__ == "__main__":
    main()

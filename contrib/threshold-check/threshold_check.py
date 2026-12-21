"""Daily check: does an account hold enough cash for the money set aside on it?

    spendable = account balance - sum(reserved category balances)

Sends a Telegram message only when something needs doing:
- spendable < 0: top up the account
- the cap category reaches its threshold: move part of it elsewhere
- the check itself fails

Runs inside the actualtap-py container, which already has actualpy and the
Actual credentials. Every personal value comes from checks.env (see
checks.env.sample).
"""

import datetime
import json
import math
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


def read_balances(account_name, category_names):
    sys.path.insert(0, "/app")
    from actual import Actual
    from actual.queries import get_accounts, get_accumulated_budgeted_balance, get_categories
    from core.config import settings

    default = next(b for b in settings.budgets if getattr(b, "default", False))
    month = datetime.date.today().replace(day=1)
    with Actual(
        base_url=settings.actual_url,
        password=settings.actual_password,
        encryption_password=settings.actual_encryption_password,
        file=default.name_or_sync_id,
    ) as actual:
        s = actual.session
        account = next(a for a in get_accounts(s) if a.name == account_name and not a.closed)
        cats = {c.name: c for c in get_categories(s)}
        balances = {n: Decimal(str(get_accumulated_budgeted_balance(s, month, cats[n]))) for n in category_names}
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
        spendable = balance - sum(cats[n] for n in reserved)
        print(f"{account_name} {balance} - reserved {sum(cats[n] for n in reserved)} = spendable {spendable}")

        messages = []
        if spendable < 0:
            topup = math.ceil(-spendable / 10) * 10
            details = "\n".join(f"{n} {eur(cats[n])}" for n in reserved)
            messages.append(
                f"{account_name} sotto soglia di {eur(-spendable)}.\n"
                f"Fai un bonifico su {account_name} di almeno {eur(Decimal(topup))}.\n\n"
                f"Saldo {account_name} {eur(balance)}\n{details}"
            )
        if cap_category and cap_threshold > 0 and cats[cap_category] >= cap_threshold:
            messages.append(
                f"{cap_category} a {eur(cats[cap_category])}, oltre la soglia di {eur(cap_threshold)}.\n"
                + (cap_hint or f"Sposta {eur(cap_threshold)} fuori da {account_name}.")
            )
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

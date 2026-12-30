# Threshold check

A daily check that an account holds enough cash for the money set aside on it:

```
spendable = account balance - sum(reserved category balances)
```

It sends a Telegram message only when spendable drops below zero, when an optional cap category reaches its threshold, when a category ends the month over the threshold in its note, or when the check fails. It runs inside the `actualtap-py` container, so it reuses actualpy and the Actual credentials from `config.yml`.

## Checks

Each Telegram message opens with the name of the check that sent it.

| Name | Runs | Alerts when | Settings |
| --- | --- | --- | --- |
| `saldo` | Daily | Spendable is below zero | `CHECK_ACCOUNT`, `RESERVED_CATEGORIES` |
| `tetto` | Daily | The cap category reaches its threshold | `CAP_CATEGORY`, `CAP_THRESHOLD`, `CAP_HINT` |
| `fine-mese` | Last day of the month | A category is above the threshold in its note | `NOTE_THRESHOLD_LABEL`, category notes |

## Install

On the Docker host, with the container's `/config` mounted from `<config-dir>`:

```sh
mkdir -p <config-dir>/checks && chmod 700 <config-dir>/checks
cp threshold_check.py <config-dir>/checks/
cp checks.env.sample <config-dir>/checks/checks.env && chmod 600 <config-dir>/checks/checks.env
# fill in checks.env, then try it without sending anything:
docker exec actualtap-py python /config/checks/threshold_check.py --dry-run

cp threshold-check.service threshold-check.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now threshold-check.timer
```

Adjust the timezone in `threshold-check.timer` to your own.

## Category thresholds

Write a line like this in a category's note, in any budget listed in `config.yml`:

```
Threshold: 1,000
```

On the last day of the month the check sends one message listing every category above its threshold, with the excess you can move. Pass `--month-end` to run this part on any other day. `NOTE_THRESHOLD_LABEL` sets the word to look for.

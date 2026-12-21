# Threshold check

A daily check that an account holds enough cash for the money set aside on it:

```
spendable = account balance - sum(reserved category balances)
```

It sends a Telegram message only when spendable drops below zero, when an optional cap category reaches its threshold, or when the check fails. It runs inside the `actualtap-py` container, so it reuses actualpy and the Actual credentials from `config.yml`.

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

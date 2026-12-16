---
title: Web app
description: Run sentinel web, give your team accounts, serve it over HTTPS, and know what an approval can do.
---

`sentinel web` serves the incidents, approvals and audit log in a browser. It needs one extra:

```bash
pip install 'sentinel-observability[web]'
sentinel web
```

## The private link

With no accounts, it prints a link such as `Open http://127.0.0.1:8600/?key=...` and opens it when the host is this computer. The key changes at every start, so the link from yesterday no longer works. Anyone who holds the link can use the app, so treat it like a password. `sentinel web new-key` makes a new key without a restart and ends the old sessions.

## Accounts

Add an account and the link stops working. The app then asks everyone to sign in. If you remove every account, the app stays closed until you start it with `--no-accounts`; that brings the private link back.

```bash
sentinel web add-user ana          # asks for the password twice
sentinel web reset-password ana
sentinel web remove-user ana       # also ends ana's sessions
sentinel web list-users
```

Names use `a-z`, `0-9`, `.`, `_` and `-`. Passwords have at least 12 characters. Every change is written to the audit log. See [the CLI reference](/sentinel-data-observability/docs/reference/cli/) for every option.

## HTTPS

On this computer, plain HTTP is fine. On a network address (`--host 0.0.0.0`, for example) `sentinel web` refuses to start unless you pick one of these:

- `--cert` and `--key`: Sentinel serves HTTPS itself.
- `--public-url https://sentinel.example.com`: a proxy in front of Sentinel does the HTTPS. Cookies become secure.
- `--insecure`: plain HTTP on the network. Use it only on a network you trust.

Add `--allowed-host` for any other name people use to reach the app.

To have Slack alerts link to an incident, set `SENTINEL_WEB_URL` to the address people use, such as `https://sentinel.example.com`. See [settings](/sentinel-data-observability/docs/reference/settings/).

## One worker

Run one `sentinel web` process against one store. It uses one worker on purpose: its locks live inside that process. Do not start a second copy, and do not raise the worker count behind a proxy.

## What an approval can do

Some suggested fixes move or delete rows in your warehouse. Every account, and anyone who holds the private link, can approve them. There are no roles. Give an account only to people you would trust to run those fixes yourself, and keep the link and the address private. The audit log records who approved what.

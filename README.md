# neu-seat-watch

Watches Northeastern course sections on the public Banner class search and pushes
a phone notification through [ntfy](https://ntfy.sh) when a seat opens.

Standard-library Python 3 only — no dependencies.

## Watched sections

Configured in the `COURSES` block of `neu_seat_watch.py`:

| Course | Scope |
| --- | --- |
| FINA 4412 | all sections |
| FINA 4220 | all sections |
| STRT 4501 | section 05 only (CRN 30303) |

## Running it in the cloud (GitHub Actions)

`.github/workflows/seat-watch.yml` runs a check every 5 minutes on GitHub's
runners, so it keeps working with your laptop closed.

Setup:

1. Push this repo to GitHub as a **public** repo. Actions minutes are unlimited
   on public repos; a private one would burn through the free monthly quota in
   about a week at this cadence.
2. Add a repository secret named `NTFY_TOPIC` set to your ntfy topic
   (Settings → Secrets and variables → Actions → New repository secret).
   Keeping it in a secret is why the topic isn't hardcoded here — on a public
   repo, anyone could otherwise subscribe to your alerts.
3. Actions tab → **NEU seat watch** → **Run workflow** to confirm it works.

Two things to know about GitHub's scheduler:

- `*/5` is the floor, and scheduled jobs often run late under load. Expect a
  5–15 minute lag, occasionally worse.
- GitHub **disables scheduled workflows on public repos after 60 days without
  commits**. Push something, or re-enable it in the Actions tab, before then.

State lives in the Actions cache so "seat opened" only fires on a change rather
than every run.

## Running it on a Mac instead (launchd)

Checks every 3 minutes with no lag, but only while the Mac is awake.

```sh
/usr/bin/python3 neu_seat_watch.py --install     # start background job
/usr/bin/python3 neu_seat_watch.py --uninstall   # stop it
tail -f ~/Library/Logs/neu-seat-watch.log        # watch it
```

`--install` copies the script to `~/Library/Application Support/neu-seat-watch/`
because launchd agents can't read `~/Desktop`. **Re-run `--install` after editing
the config** or the running copy keeps the old settings.

Use `/usr/bin/python3`. The python.org 3.10 install has no CA bundle and fails
every HTTPS call; repair it with `/Applications/Python 3.10/Install Certificates.command`
if you'd rather use that one.

## Other commands

```sh
/usr/bin/python3 neu_seat_watch.py --terms         # list term codes
/usr/bin/python3 neu_seat_watch.py --test-notify   # send a test push
/usr/bin/python3 neu_seat_watch.py --once          # check once and exit
/usr/bin/python3 neu_seat_watch.py                 # loop in the foreground
```

Environment overrides: `NEU_TERM`, `NTFY_TOPIC`, `NTFY_SERVER`, `NEU_STATE_FILE`.

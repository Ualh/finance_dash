# Parallel requests

A page asks the API for several things at once: the Overview loads its figures, its returns and the theme together, and a page that was opened from a link does the same. The app runs on one database connection, so every request must wait its turn and still answer. This feature is the check that they do: a single request passing proves nothing, because the app once answered a page load's parallel requests with errors while each of them passed alone.

## Sub-features

- `par-burst` fires a page's requests all at once, several rounds over, and every one answers 200 with no traceback in the server log.
- `par-page-load` opens the Overview, Crypto and Net worth pages in the browser, each of which sends its requests together, and they show their figures, not an error.

## How to get to it (user POV)

- Open any page: the Overview (`/`), `/crypto`, `/net-worth`.
- Reload a page, or move between pages quickly: each load sends its requests together.

## Driving it with control.sh

Preconditions:

- Baseline instance with data in it: run `$S seed $RUN` first, so the requests have work to do (an empty database answers quickly and proves little). Launch with `FD_VERIFY_ALLOW_FX=1` if `/returns` should price its deposit.

- **Burst.** Run `$S burst $RUN`: 8 rounds of `/returns`, `/overview`, `/crypto/holdings`, `/settings/theme` and `/dashboard`, 40 requests at once. It prints a count per answer (`8 200 /returns` …), then `ok    every request answered 200 and the server log gained no traceback`, and exits 0. `FAIL` and exit 1 mean a request did not answer 200 or the server logged a traceback: report it as a product gap with the output.
- **Heavier.** Run `$S burst $RUN 20`: 100 requests at once, the same answer.
- **Page loads.** `$S browser $RUN open "$($S url $RUN)/"`, then `open` `/crypto` and `/net-worth`, in a row. Each snapshot shows its figures (`"Returns"` with its accounts, `"CHF …"`), never a red error line, and `$S doctor $RUN` is still all `ok`.
- **Proof.** The `burst` output in `transcript.md` with its exit code, and the three snapshots.

## Gotchas

- Run it after seeding and after a few page drives, not on a bare instance.
- The server log gains a traceback of its own when a sync is pressed on a seeded instance (the wallet explorer is unreachable by design); `burst` counts only tracebacks that appear during the burst.
- The burst is read-only: it sends GET requests and writes nothing.

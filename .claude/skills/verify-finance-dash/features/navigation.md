# Navigation

Four pages hang off the bottom tab bar on a phone and the header on a desktop: Overview, Net worth, Update and Settings, each with a line icon; the page you are on shows a solid icon. The Crypto, Stocks and Trading pages are not tabs: they open from the accounts that have them, and from a direct link. Every page loads from its own address, and a reload keeps you on it.

## Sub-features

- `nav-tabs` shows `link "Overview"`, `link "Net worth"`, `link "Update"` and `link "Settings"` in the bottom bar at phone width (390 px).
- `nav-header` shows the same four links in the header from desktop width (1280 px), and hides the bottom bar.
- `nav-icons` draws a line icon beside each tab name and a solid one for the page you are on, which also has `aria-current="page"`.
- `nav-direct` opens `/`, `/net-worth`, `/crypto`, `/stocks`, `/trading`, `/update` and `/settings` as pages, not as the API's JSON, on a first load and on a reload.
- `nav-account-pages` opens Crypto, Stocks and Trading from the account rows: see [Overview](./overview.md), [Dashboard](./dashboard.md), [Crypto](./crypto.md), [Stocks](./stocks.md), [Trading](./trading.md).

## How to get to it (user POV)

- Choose a tab in the bottom bar, or a header link on desktop.
- Type or reload an address.

## Driving it with control.sh

Preconditions:

- Baseline instance, 390 px wide.

- **Phone bar.** `$S browser $RUN open "$($S url $RUN)/"`: the snapshot's last `navigation` holds the four links, and `header` has no `navigation "Pages"` once the page is 390 px wide.
- **Icons.** `$S browser $RUN open "$($S url $RUN)/net-worth"`, then `$S browser $RUN eval "() => [...document.querySelectorAll('#tab-bar a')].map(a => a.textContent.trim() + ':' + a.getAttribute('aria-current') + ':' + (a.querySelector('svg').getAttribute('fill') || 'none')).join(' | ')"`. Net worth reads `page:currentColor` (solid), the other three `null:none` (line). Repeat on `/update` and `/settings`: only the current tab is solid.
- **Desktop header.** `$S browser $RUN resize 1280 800`, reload: `navigation "Pages"` holds the four links with the same icons, and `$S browser $RUN eval "() => getComputedStyle(document.querySelector('#tab-bar')).display"` prints `none`. Resize back to `390 844`.
- **Direct links.** Open each of the seven addresses by URL: each shows its own `heading` (`Overview`, `Net worth`, `Crypto`, `Stocks`, `Trading`, `Cash withdrawal`, `Settings`), not JSON. Reload one: it stays.
- **Proof.** A phone screenshot of the tab bar on two different pages and a desktop screenshot of the header, plus the `eval` outputs.

## Gotchas

- The `Note` pill the live app shows above the tab bar comes from scripts on the tailnet. The browser here is proxied to nowhere, so it never loads and no `button "Note"` exists in a snapshot. If one ever appears, leave it alone.
- In a full-page screenshot the fixed tab bar is drawn in the middle of the page: take viewport shots.
- `/crypto`, `/stocks` and `/trading` have no tab, so a `link "Crypto"` does not exist.

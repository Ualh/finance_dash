# Settings

The Settings page (`/settings`) holds three things: the theme (light or dark), the display currency (CHF or USD) and the list of hand-typed holdings with their values editable (see [Other holdings](./other-holdings.md)). The theme and the currency are stored on the server, so they survive a reload and apply to every page. The header carries a theme button on every page.

## Sub-features

- `set-theme` switches light and dark from `button "Dark"` / `button "Light"` in Settings; `Current: …` follows.
- `set-theme-header` switches the same theme from the header's `button "Switch to dark mode"` / `button "Switch to light mode"` on any page.
- `set-currency` switches the display currency from `Display Currency`; the same choice is in the Overview and Net worth headers.
- `set-holdings` lists the manual holdings (covered in [Other holdings](./other-holdings.md)); with none it says `No manual holdings yet.`

## How to get to it (user POV)

- Choose `link "Settings"` in the tab bar (phone) or header (desktop), or open `/settings`.
- The theme button in the header of any page.

## Driving it with control.sh

Preconditions:

- Baseline instance, 390 px wide, `Current: Light` and `Current: CHF`.

- **Open.** `$S browser $RUN open "$($S url $RUN)/settings"`: `heading "Settings"`, `"Theme"`, `"Current: "` `"Light"`, `"Display Currency"`, `"Manual Holdings"` and `"No manual holdings yet."`.
- **Theme.** `$S browser $RUN click "$($S ref $RUN 'button "Dark"')"`: `Current: ` reads `Dark` and the button now says `Light`. `$S sql $RUN "select key, value from settings"` prints `theme|dark`. Reload: still dark. Choose `button "Light"` to restore.
- **Header button.** On `/net-worth`, `$S browser $RUN click "$($S ref $RUN 'button "Switch to dark mode"')"`: the button becomes `button "Switch to light mode"`; click it to restore.
- **Currency.** `$S browser $RUN click "$($S ref $RUN 'button "USD"')"`: `Current: ` reads `USD`, and `$S sql $RUN "select value from settings where key='display_currency'"` prints `USD`. Choose `button "CHF"` again and check it prints `CHF`.
- **Proof.** A screenshot of Settings in dark, the `sql` reads for both settings.

## Gotchas

- The currency choice persists on the server and every other recipe asserts `CHF`: restore it. A freshly loaded page shows CHF until the stored choice arrives, with `button "CHF"` disabled, so a click on it right after a reload does nothing; wait for `$` before choosing CHF.
- Without `FD_VERIFY_ALLOW_FX=1`, a fresh instance has no rate: after choosing USD the Overview and Net worth pages say `no exchange rate from CHF to USD` instead of showing amounts.
- Leave the theme as you found it: it is stored in the instance's database, not the browser.

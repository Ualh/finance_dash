# Cash withdrawals

When the captain takes cash out, they record the amount, the date and an optional note on the Update page. The five records with the latest dates are listed with a delete button. Cash counts as spent in its month (shown on the Dashboard as `CHF … cash`, only when a bank feeds that month) and never changes net worth; when a Wise debit of the same amount lies within 3 days (such as the ATM withdrawal itself), the money is counted once.

## Sub-features

- `cash-record` stores an amount, a date and a note.
- `cash-list` shows the five records with the latest dates, latest first.
- `cash-delete` removes a record.
- `cash-invalid` refuses an empty, zero or non-numeric amount (`Enter a number, for example 42500 or 1250.75.`, `Enter an amount greater than zero.`).
- `cash-spending` adds the amount to a bank-fed month's spending and never changes net worth.

## How to get to it (user POV)

- On the Update page (`link "Update"` or `/update`), the `Cash withdrawal` section: `textbox "Amount (CHF)"`, the `Date` field (today by default), `textbox "Note"`, `button "Record cash"`.
- Delete with `button "Delete <YYYY-MM-DD> withdrawal"` next to a listed record.

## Driving it with control.sh

Preconditions:

- Baseline instance, 390 px wide, no cash recorded.

- **Open the Update page.** Run `$S browser $RUN open "$($S url $RUN)/update"`.
- **Invalid amount.** Choose record with the amount empty. Run `$S browser $RUN click "$($S ref $RUN 'button "Record cash"')"`. The status reads `Enter a number, for example 42500 or 1250.75.` and `$S sql $RUN "select count(*) from cash_withdrawals"` prints `0`. Fill `0` and record: `Enter an amount greater than zero.`
- **Record.** Run `$S browser $RUN fill "$($S ref $RUN 'textbox "Amount (CHF)"')" 200`, `$S browser $RUN fill "$($S ref $RUN 'textbox "Note"')" "ATM verify"`, `$S browser $RUN click "$($S ref $RUN 'button "Record cash"')"`, then `$S browser $RUN wait "cash recorded"`. The status reads `CHF 200 cash recorded.` and the list shows `"<today>"`, `" · ATM verify"`, `"CHF 200"` and `button "Delete <today> withdrawal"`.
- **Stored.** `$S sql $RUN "select date, amount_chf, note from cash_withdrawals"` prints `<today>|200.0|ATM verify`.
- **Not net worth.** Open `/net-worth`. The net worth total is unchanged from before the record, and no `Spent in` line appears (no bank feeds this instance).
- **Delete.** Back on `/update`, run `$S browser $RUN click "$($S ref $RUN 'button "Delete <today> withdrawal"')"` with today's date. The row disappears and the `sql` query prints no rows.
- **Proof.** The snapshot after `Record cash`, a screenshot of the list, the Dashboard screenshot, and the `sql` outputs before and after delete.

## Gotchas

- To record another date, click `spinbutton "Month Month"` and `type MMDDYYYY`; `fill` on the date field does not reach the form.
- Delete has no confirmation and is immediate.
- Two records on the same date have the same button name; the first match is the newest.
- `cash-spending` and the matching need a stored bank statement line, and no user path creates one: report them as not verified here. Tests cover them.
- The list is ordered by the withdrawal's date, not by when it was entered: a backdated record can fall outside the five shown.

# ROOT-ROUTE-06 — a Settings save checks the whole form before it changes anything (row S46)

Owner, MARS Upgrade Table row S46 ("A refused Settings save still changes things in memory"): "OK", and
21 Dec 2026: "ship S46 after S39 once all 12 checks pass". Built on row S44 (same page).

## Fault

`web/routes/settings_routes._settings_save_body` (the Settings page and the Den's algo form both post to it):
- it switched the running scan category (`cfg.mode`) FIRST; a later refusal (stock list too long, unknown
  names) returned without undoing it, while the page said "Nothing was changed";
- if the NSE stock-list file could not be read, `known` was empty and every typed name was accepted unchecked;
- a typed `nan` was stored as a real number in a decimal field; a typed `inf` in a whole-number field raised
  `OverflowError` (not caught by the `TypeError, ValueError` guard) half-way through, after the fields before
  it had been set in memory.

## Change

- The form is checked first and applied only when all of it passes: the category, the stock list and every
  number are parsed into pending values; the running config changes only after the last check.
- Only names NOT already in the running list are checked against the stock-list file (review: the weekly
  rebuild stores held, watched and owner-list names without checking them, so one that later left the file
  refused every edit of the list). The file is read strictly (`load_full_universe(strict=True)`): missing,
  empty or damaged = `saved=universe_unreadable` when the edit adds a name; before, a missing file answered with
  the built-in Nifty-200 list, so real NSE names outside it were refused as "not on NSE". The banner says the
  state lasts until the file is refreshed (08:50 daily, or a deploy) and that removing names, and every other
  field with the list left as it is, still save. The list coming back exactly as shown is still not checked
  (the ROOT-ROUTE-07 rule), so an unreadable file cannot block an unrelated change.
- A number that is not finite (`nan`, `inf`, `-inf`, `1e400`) refuses the whole save by name:
  `saved=invalid_number&field=<name>`, banner naming the field. Unparseable text is still skipped as before.

## Money impact

None on buying or selling rules. A mistyped or refused Settings save no longer leaves the engine scanning in a
category the owner did not save, and a `nan` can no longer reach a money setting (a stop, a share, a size).

## Tests

`web/tests/test_settings_check_first_2026_12_21.py`: a refused universe and a too-long list leave the category
and every field as they were; an unreadable stock list (raises or empty) refuses typed names and changes
nothing; an unchanged list is not checked against the file; `nan`/`inf`/`-inf`/`1e400` in decimal and
whole-number fields are refused by name with nothing changed; a clean save still applies everything;
unparseable text is still skipped; a valid list edit sent with a 'nan' is not half-applied; the page says why
for both new refusals. 13 of the 16 fail on the code before this change (the other 3 pin unchanged behaviour).
Review (22 Dec): a missing file is unreadable, not Nifty-200; a running name that left the file does not
block an edit (a new name off the file is still refused); removing names saves with the file unreadable. The
old stubs took no arguments, so they now record the strict read and the test checks it outside the stub (the
route catches anything raised inside it, so an assertion there could never fail - third review, 22 Dec). One existing test overwrote the value its fixture
restores and left a one-name scan list for later tests; fixed.
Mutation check: 14 of 14 guards caught (one equivalent mutation dropped).

## Review (22 Dec: with S30 and S39, a skeptic per lens, a critic)

Upheld and fixed: the unreadable refusal never fired for a missing file (the loader fell back to the
Nifty-200 list); an edit was refused for a running name the owner never typed (pre-existing, same line);
(critic) the banner said "try again in a minute" for a state that lasts until the file is refreshed.
Refuted: a 1/0 switch box sent blank or 'nan' reads as OFF (decided behaviour since 27 Jul and 15 Oct; a
browser cannot type 'nan' into a number box and a normal save posts 1/0); range checks on numbers (no
limits are defined; inventing them is an owner decision - out-of-range values were accepted before too).

## Deployment

PR damandamanaulakh-tech/MARS#273 squash-merged 07:31 IST 23 Dec 2026 on the owner's order ("ship S46 after
S39 once all 12 checks pass"; 22 Dec: "One at a time"), after three independent review rounds, all 12 CI
checks passed on 21704c0, the full local suite passed (5,343) and with live health clean (market closed, no
job running, before the 08:30 price top-up; last book save 06:26 IST, write_error None, pending exports 0).
Main = `95b9de136be018a89b7c91fc9bb54a1284b8810b`.
Live 07:33 IST 23 Dec: `/healthz` `build_commit` = `95b9de136be018a89b7c91fc9bb54a1284b8810b`, book save confirmed 07:32:39 IST by the new
process, write_error None, pending exports 0.

Runtime proof owed (owner login): a Settings save. A clean save still says saved; a save with a name that is
not on the NSE list, a list that is too long, or a number that is not finite is refused, names what was
wrong, and leaves the scan category and every field as they were.

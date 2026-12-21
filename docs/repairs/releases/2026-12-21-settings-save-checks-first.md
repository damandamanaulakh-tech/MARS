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
- An edited stock list when the stock-list file cannot be read (it raises or is empty) is refused:
  `saved=universe_unreadable`, banner "the NSE stock-list file could not be read ... Nothing was changed". The
  list coming back exactly as shown is still not checked (the ROOT-ROUTE-07 rule), so an unreadable file cannot
  block an unrelated change.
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
Mutation check: 10 of 10 guards caught (one equivalent mutation dropped).

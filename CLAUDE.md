# Budget Robot

Python 3.12 + uv. The worker runs in Docker (see compose.yaml).

- Check: `uv run pytest -q && uv run ruff check && uv run ruff format --check && uv run mypy src && python3 scripts/privacy_scan.py`
- This repo is PUBLIC and the app handles personal finances. Never commit real statements, account/card/routing
  numbers, names, addresses, hostnames, emails, tokens or credentials. Test fixtures are hand-written fakes
  ("Example Bank"); card numbers in them must fail the Luhn check. `scripts/privacy_scan.py` enforces this in the
  pre-commit hook and in CI.
- Tests use `MemoryDrive` and `MemorySheetStore`; never call Google APIs in tests.
- The Sheet is the source of truth. Find columns by header name (schema.py), never by position; header rows show `schema.label(key)` and are
  matched back with `schema.key_of`. Text written to the
  Sheet goes through `sheet.cell_value`, which stops payee text from becoming a formula.
- Never store or log full account numbers: `models.mask_account` keeps the last 4.

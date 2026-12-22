# Contributing to OrgScrapper

Thanks for helping. Bug reports, fixes, new job-title keywords and translations are all welcome.

## Set up

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt     # Windows: .venv\Scripts\pip ...
.venv/bin/python app.py                           # Windows: .venv\Scripts\python app.py
```

The whole backend is `app.py` (FastAPI). The whole interface is `static/index.html` (plain CSS and D3,
no build step): edit it and reload the page.

## Before a pull request

- Run `python -m pytest`. The tests are offline: they stub Wikidata, Wikipedia, websites and search.
  Add a test for any behaviour you change, in `tests/test_app.py`.
- Keep the app free to run: no paid API, no API key, no mandatory account or service.
- Keep requests polite: pauses between queries, page limits, `robots.txt` respected.
- Keep the scope: OrgScrapper reads public search results, public pages and the user's own files. Pull
  requests that log in to sites, bypass rate limits or bot protection, guess e-mail addresses, or
  collect data about private individuals beyond their public professional profile will not be accepted.

## Good first contributions

- **Job titles in another language:** add keywords to the department and tier lists near the top of
  `app.py`, with tests in `test_classify_role`.
- **A company whose leadership page is not read:** open an issue with the company name and the page
  address.
- **Interface translations:** the interface is in English; a translation system is welcome.

## Reporting a bug

Open an issue with: what you did, what you expected, what happened, the company name if relevant, and
the text of the window where OrgScrapper runs.

Security problems: see [SECURITY.md](SECURITY.md).

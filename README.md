# Football Model Version 1

A football scouting and analytics platform designed to connect film observations with structured data.

## Goal

Transform football film observations into traceable, searchable, and understandable data that can help identify tendencies, adjustments, counters, and outcomes.

## Football Intelligence Service

The intelligence service maintains a shared terminology registry and learns from contextual evidence and explicit human decisions. Its knowledge is global; interpretation context describes the kind of source being read (for example, a roster or staff directory), never a particular school or team.

The service keeps three things separate:

- **Trusted knowledge:** approved concepts and aliases.
- **Observed evidence:** original source labels, sample values, nearby headers, source URLs, page structure, and extraction batches.
- **Human decisions:** approvals, rejections, and corrections with the context and evidence that informed them.

An exact alias match alone is not sufficient for automatic mapping. The service checks the surrounding record and observed values. When evidence is insufficient or conflicting, the result stays ambiguous for review. A rejected label-to-concept relationship is scoped to its semantic context; it does not blacklist that label globally.

### Database setup

The intelligence service uses its own PostgreSQL database. It does not use the desktop application's Football-Model1.0 database.

Configure these values in the repository's .env file:

```dotenv
INTELLIGENCE_DB_NAME=FootballIntelligence
INTELLIGENCE_DB_USER=postgres
INTELLIGENCE_DB_PASSWORD=your_password
INTELLIGENCE_DB_HOST=localhost
INTELLIGENCE_DB_PORT=5432
```

Install the service dependencies:

```powershell
python -m pip install fastapi uvicorn "psycopg[binary]" python-dotenv
```

From the repository root, apply the ordered SQL migrations:

```powershell
python -m intelligence_service.migrate
```

The migration runner tracks applied versions and checks file checksums. It is safe to run again after a successful migration. It can baseline an existing database only when the original concepts and aliases tables pass a basic schema check; partial or incompatible legacy schemas stop with an error rather than being guessed at.

Start the API:

```powershell
python -m uvicorn intelligence_service.app:app --reload
```

API documentation is available at http://127.0.0.1:8000/docs while the service is running.

### Desktop human review

With the intelligence API running, open **Review Shared Roster Intelligence** from the desktop application's roster-management area. The same review dialog is also available from the roster extractor and the import/mapping dialogs.

The review screen retrieves pending alias and concept candidates from the API. It displays the original source label, semantic context, sample values, nearby headers, surrounding record, source URL, and structural evidence. Reviewers can:

- Approve an alias against an existing active concept.
- Correct a specific observation to another active concept. The correction is saved only in that observation's semantic context.
- Reject a specific label-to-concept relationship without rejecting the label everywhere.
- Reject a pending candidate in its own context.
- Propose a new global concept. A proposal remains untrusted until explicitly approved.

The column destinations selected in a single import-mapping dialog are intentionally import-only. They do not silently become shared intelligence decisions.

### Human review endpoints

- GET /v1/candidates/pending — pending alias and concept proposals with their source observations.
- GET /v1/concepts — active concepts available for mapping.
- POST /v1/candidates/approve — approve an alias against an existing concept.
- POST /v1/candidates/reject — reject a terminology candidate.
- POST /v1/candidates/propose-concept — submit a proposed concept for review.
- POST /v1/concepts/approve-candidate — create a trusted concept after approval.
- POST /v1/mappings/reject — reject one observed label-to-concept relationship in its context.
- POST /v1/mappings/correct — apply a corrected mapping in that context.

Applied migration files are immutable. Schema changes must be added as a new, numbered SQL migration.

## Project Status

Development


## Desktop application database

The desktop Football Model uses the separate `Football-Model1.0` PostgreSQL database. Its connection settings are read from environment variables; database passwords are not stored in Python source.

Add these values to the repository-root `.env` file (the file is ignored by Git):

```dotenv
FOOTBALL_DB_NAME=Football-Model1.0
FOOTBALL_DB_USER=postgres
FOOTBALL_DB_PASSWORD=replace_with_your_rotated_postgres_password
FOOTBALL_DB_HOST=localhost
FOOTBALL_DB_PORT=5432
```

The desktop application loads this file when `python-dotenv` is installed. Install the desktop runtime dependencies with:

```powershell
python -m pip install PySide6 "psycopg[binary]" python-dotenv PyMuPDF requests beautifulsoup4
```

For JavaScript-rendered play-by-play websites, install the optional browser fallback:

```powershell
python -m pip install playwright
python -m playwright install chromium
```

Static HTML website imports, clipboard imports, and selectable-text PDF imports do not require Playwright. Scanned PDFs still require OCR before they can be imported.

On application startup, the desktop app applies pending, checksum-verified SQL migrations from `src/migrations`. Applied migration files are immutable; later schema changes must use a new numbered migration. Existing game location text and existing play records are not rewritten by the foundation migration.

After login, the backup manager creates and verifies a PostgreSQL backup of the desktop database. When `INTELLIGENCE_DB_PASSWORD` is configured, it also backs up the separate shared roster-intelligence database. Backups are stored outside the repository in `~/FootballIntelligenceBackups`, with the three newest verified backups retained per database.

**Security:** if a database password was ever committed to source control, rotate it in PostgreSQL before configuring the new environment variable. Removing it from the current source does not erase it from Git history.

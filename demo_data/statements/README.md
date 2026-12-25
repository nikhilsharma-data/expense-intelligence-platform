# Synthetic Demo Statement Pack (`demo_data/statements/`)

Completely fictional, INR-denominated statements prepared for the January 2027 Expense Intelligence Platform final demo. No real customer, bank, or account data is used.

All files were validated offline against the application's actual parsers (`statement_parser.py` and `main._parse_uploaded_statement()`).

## Inventory and Suggested Demo Flow

| File | Format | Rows | Coverage period | Demo purpose |
|---|---|---:|---|---|
| `01_aug_2026_statement.csv` | CSV (`Amount (INR)`) | 13 valid | Enter manually: `2026-08-01` to `2026-08-31` | Complete month #1 (Append). Contains 2 unfamiliar merchants (`KAVERI ARTISAN CO`, `VINDHYA CRAFTS DEPOT`). |
| `02_sep_2026_statement.csv` | CSV (`Amount (INR)`) | 13 valid | Enter manually: `2026-09-01` to `2026-09-30` | Complete month #2 (Append). Repeats `KAVERI ARTISAN CO` (demonstrates saved merchant-rule reuse) + `SOLSTICE BOOKWORKS`. |
| `03_oct_2026_statement.csv` | CSV (`Amount (INR)`) | 13 valid | Enter manually: `2026-10-01` to `2026-10-31` | Complete month #3 (Append). Unlocks 1-month forecast (`2026-11`, `53,262.00 INR`). Contains Shopping spike (`MYNTRA FESTIVE APPAREL`, `-18,500.00`). |
| `04_nov_2026_statement.csv` | CSV (`Amount (INR)`) | 12 valid | Enter manually: `2026-11-01` to `2026-11-30` | Complete month #4 (Append). Unlocks `2026-12` forecast (`53,256.33 INR`) + chronological MAE/RMSE holdout table (2 periods). Contains `RS ENTERPRISES`. |
| `05_dec_2026_separate_import.xlsx` | XLSX (`Withdrawal (INR)` / `Deposit (INR)`) | 8 valid | Enter manually: `2026-12-01` to `2026-12-31` (or `2026-12-01` to `2026-12-22` for partial-month demo) | Separate Excel import demo using Debit/Credit columns. Repeats `KAVERI ARTISAN CO`. |
| `06_dec_2026_text_statement.pdf` | 2-page text PDF (`pdfplumber` + `pypdf`) | 7 valid | **Auto-detected:** `2026-12-01` to `2026-12-31` (`extracted_metadata`) | Text-based PDF demo matching `PDF_LINE_TRANSACTION_RE` with explicit period and `INR` metadata. |
| `07_preview_invalid_row.csv` | CSV (`Amount (INR)`) | 3 valid, **1 invalid** | **Preview-only** | Row 4 has invalid date `32/13/2026` to demonstrate server rejection, inline correction, or explicit exclusion. |
| `08_preview_duplicate_candidate.csv` | CSV (`Amount (INR)`) | 4 valid | **Preview-only** | Row 2 repeats `2026-08-05 SWIGGY ORDER -480.00` (cross-file match after importing Aug 2026 in Append mode); rows 3–4 repeat `2026-08-18 METRO TICKET -120.00` (intra-file duplicate candidate). |

## Important Notes

- **Preview-only files:** Do **not** commit `07_preview_invalid_row.csv` or `08_preview_duplicate_candidate.csv` during the main demo narrative unless intentionally showing inline row correction or duplicate handling.
- **Manual vs. extracted coverage:** Only `06_dec_2026_text_statement.pdf` carries explicit statement-period metadata (`2026-12-01` to `2026-12-31`, `extracted_metadata`). For all CSV and XLSX samples without extracted period metadata, enter the coverage start and end dates manually in the import preview before committing.
- **Alternative December files:** `05_dec_2026_separate_import.xlsx` and `06_dec_2026_text_statement.pdf` are separate December 2026 samples (different fictional transactions). Use them as preview-only demonstrations by default, or pick one if intentionally extending Aug–Nov into December (or demonstrating Replace mode cleanly).
- **Synthetic-only data & credentials:** All names, merchants, dates, and INR amounts are synthetic. Do **not** import real bank statements into the demo environment, and do **not** record demo account passwords in repository documentation.
- **Git ignore note:** `.gitignore` ignores `*.pdf`, so `06_dec_2026_text_statement.pdf` is intentionally untracked by default unless explicitly added later.
- **PDF constraints:** Scanned/image-only PDFs and PDFs containing unsupported cover/summary pages remain unsupported by the application's strict page-completeness safeguards.
- **CLI forecast check example:**
  Combine Aug–Nov CSV rows into a single local export CSV (with lowercase `date,amount` columns; expenses negative) and run:
  `.\.venv\Scripts\python.exe scripts\evaluate_forecast.py combined_aug_nov.csv --coverage 2026-08-01:2026-11-30`
  Repeat `--coverage START:END` for multiple non-contiguous periods. Statement coverage must be supplied explicitly and is never inferred from transaction dates.

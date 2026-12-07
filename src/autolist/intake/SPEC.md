---
module: intake
status: approved         # fast-track scope (single email, one or more products), from docs/fast-track-pipeline.md (PR #39, DEV 14.11.2026). Invoices (xls/xlsx/csv/pdf) stay phase 3.
approved_by: DEV (Or)
approved_at: 2026-11-14
phase: 1 (fast track), 3 (invoices)
---

# intake

## Purpose
Turns a `ChannelMessage` from the owner into products with quoted facts. It also guards the attachments. Missing values stay missing: they are listed, never filled.

## Files
| File | Phase | Does |
| --- | --- | --- |
| `attachment_guard.py` | 1 | Decides which attachments are usable photos and prepares them. |
| `request_parser.py` | 1 | Runs `extract_request` v2 and checks its output. |
| `invoice_parser.py`, `invoice_images.py` | 3 | Supplier invoices. |

## Inputs
`parse_request(message, *, llm, intake, required, job_id) -> ParsedRequest`
- `message`: `ChannelMessage` (already sender-verified by `channels`).
- `intake`: `IntakeConfig` (`store.yaml` → `intake`).
- `required`: required detail keys from the playbook (`listing.required`). Not in code.

## Outputs
`ParsedRequest` (core):
- the products, one `ProductRequest` each: quoted facts, photo indexes, `printed_text`, missing required keys, and unverified fields
- whether the products are clearly separated
- unassigned photos
- the model's questions
- rejected attachments (name and reason)
- the accepted photos

## Security (end to end)
- **Email text, file names and image content are untrusted.** Text and names go into the prompt inside `<untrusted>` tags, photos as image blocks. The prompt states that text inside a photo is data.
- **The model's output is checked, not trusted:**
  - A value without an exact quote of the email text is dropped and reported in `unverified_fields`.
  - A photo index outside the accepted list is dropped.
  - Missing required details come from the playbook list, not from the model.
- **Attachments are checked by decoding, not by the declared MIME type:**
  - type, size and count limits come from `store.yaml`;
  - HEIC/HEIF photos (iPhone camera) are read through `pillow-heif` and re-encoded to JPEG like any other photo (DEV, 15.11.2026);
  - the pixel count is checked from the header before decoding (decompression bombs);
  - accepted photos are re-encoded, which strips EXIF and anything appended to the file, and downscaled to `intake.llm_image_max_edge_px`.
- **File names** are reduced to a display-only form: no path, no markup characters, at most 80 characters.
- **No reply text in code.** Questions about dropped or missing values are rendered from the store repo's `needs_info` template.
- **Cost:** the extraction call goes through the cost ledger. Image tokens are included in the estimate (`llm` SPEC).

## Side effects
None besides the LLM call (paid, through the ledger).

## Errors
`CostCapExceeded`, `LLMOutputInvalid` and `LLMUnavailable` from `llm`. A missing playbook key raises `ConfigMissing`.

## Allowed dependencies
`autolist.core`, `autolist.llm`, Pillow, pydantic.

## Not responsible for
- Deciding what happens with missing details (orchestrator).
- Wording questions to the owner (store repo templates).
- Fetching the email (`channels`).

## Acceptance criteria
**Unit (fake LLM, synthetic images):**
1. Quoted facts are kept.
2. An unquoted value is dropped and listed.
3. Missing required keys include "photo" when there is no photo.
4. Out-of-range photo indexes are dropped.
5. A declared image type that does not decode is refused.
6. The pixel limit is checked before decoding.
7. EXIF is stripped.
8. File names are sanitized.

**Live:** the P0-07 email samples plus new fast-track cases are re-run with v2 through the `live` workflow, within the phase-0 Anthropic budget. The cases are: two products with photos, a shared price that cannot be assigned, a photo with printed text, and an injection inside an image.

## Phase 3: supplier invoices — status: approved (P3-01, DEV 07.12.2026)
The plan was approved by DEV on 29-30.11.2026 (store `tasks/phase-3.md`, D1-D7). This section is the module contract.

### Purpose
Turn a spreadsheet attached by the owner (xls, xlsx, csv) into numbered rows of whitelisted cells and the photos of each row. Every other cell is dropped inside the parser.

### Files
- `xls_convert.py`: `to_xlsx(data: bytes) -> bytes`. LibreOffice headless converts xls to xlsx. It runs on a copy in a fresh temporary directory, with no network (empty proxy settings, no user profile reuse) and a time limit (`invoice.convert_timeout_s`). It runs after the attachment guard's size and count limits.
- `invoice_parser.py`: `parse_invoice(data, filename, config: InvoiceConfig, to_xlsx) -> (InvoiceSheet, forbidden: frozenset[Decimal])`. xlsx through openpyxl, with formulas read as values. csv through the csv module. xls through `to_xlsx` first.
  - The header row is the first row, within `invoice.header_search_rows`, whose cells match the names in `invoice.columns` (case and surrounding spaces ignored). At least `model` and `description` must match.
  - A row counts only when it has a model and a description. A totals row has neither.
  - Rows with the same model and the same description (after whitespace is normalised) are merged into one row: the quantities are summed, the photos are joined, and `merged_rows` lists the sheet rows. The digest says they were merged (DEV 07.12.2026: two products with one model would be blocked by the duplicate check). Rows of one model with another description stay separate (D3).
  - Weights (gross and net) are not read: in an invoice they are totals for a row, not per unit (DEV 07.12.2026). Carton size is kept as text, as written.
  - A cell is kept only if its column is in the whitelist. FOB, Amount, totals, bank, addresses, phones and VAT never enter `InvoiceSheet`. Their names are not logged either; the parser logs only the count of dropped columns.
- `invoice_images.py`: `images_by_row(xlsx: bytes, rows: list[int]) -> dict[int, list[bytes]]`. These are the embedded pictures anchored to each row (openpyxl drawing anchors). A picture anchored outside every row is dropped and counted. Every picture passes through the attachment guard's image checks (type, size, decode, downscale).

### Models (`core/models.py`, proposed)
- `InvoiceConfig`: `columns: dict[Literal["model","description","quantity","unit","carton_size"], list[str]]`, `cost_columns: list[str]` (the header names of the supplier's cost columns; their numbers are returned apart as `forbidden`, for the writer's fact check only), `header_search_rows: int`, `max_rows: int`, `convert_timeout_s: int`. All are required; none has a default in code.
- `InvoiceRow`: `sheet_row: int` (the row number in the file), `merged_rows: list[int]` (empty when not merged), `model: str`, `description: str`, `quantity: Decimal | None`, `unit: str | None`, `carton_size: str | None`, `photos: list[ReferenceImage]`.
- `InvoiceSheet`: `rows: list[InvoiceRow]`, `dropped_columns: int`, `pictures_without_row: int`.

### Errors
`InvoiceUnreadable(reason)` when there is no header row, the file cannot be opened or converted, or there is no row. The orchestrator sends the owner the reason in plain words. It never guesses columns.

### Not responsible for
Sale prices: they come only from the owner (D7). The orchestrator owns the batch and the jobs. The images module classifies the photos.

### Acceptance criteria (synthetic files only, generic values)
1. An xlsx with whitelisted and other columns gives `InvoiceSheet` objects in which no value of a non-whitelisted column appears anywhere. The test searches the whole model dump for each dropped value.
2. A totals row and empty rows are not rows. A row of the same model with another description is its own row. Two rows with the same model and description are one row, with the quantities summed and `merged_rows` set.
3. The header is found below a supplier block of N rows. A file without a header → `InvoiceUnreadable`.
4. xls → `to_xlsx` → the same rows. The conversion has a time limit and no network (a test with a fake converter; one live run on the real file in the store repo).
5. The pictures of row k are returned for row k. A picture outside the rows is counted, not attached.
6. csv with a BOM and a semicolon separator.

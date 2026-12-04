# Dependency and License Inventory (§5)

Every runtime and dev dependency is listed here before use. Licenses are read from installed package metadata (`importlib.metadata`). AGPL and other copyleft licenses need explicit approval before adoption.

**Last verified:** 2026-12-02, Python 3.14.

## Python: `core/` (po_core)

| Package | Version | License | Use | Notes |
|---|---|---|---|---|
| pydantic | 2.14.4 | MIT | Data models, profile model | |
| pydantic_core | 2.50.5 | MIT | (pydantic dependency) | |
| jsonschema | 4.26.0 | MIT | Profile JSON Schema validation (§8.3) | |
| pdfplumber | 0.11.11 | MIT | Native PDF words + bounding boxes (step 0.6) | Installed, not used yet |
| pdfminer.six | 20260107 | MIT | (pdfplumber dependency) | |
| pypdfium2 | 5.15.2 | BSD-3-Clause / Apache-2.0 (+ bundled PDFium deps) | (pdfplumber dependency, page rendering) | Review bundled dependency licenses before distribution |
| pillow | 13.0.0 | MIT-CMU | (pdfplumber dependency) | |
| charset-normalizer | 3.5.3 | MIT | (pdfminer dependency) | |
| cryptography | 51.0.0 | Apache-2.0 OR BSD-3-Clause | (pdfminer dependency, encrypted PDFs) | |
| openpyxl | 3.1.5 | MIT | Master data workbook import (step 2.1), `master` extra; XLSX export writer (Phase 4) | Import: read-only, values only (`data_only`), no macros or formulas evaluated. Export: text cells forced to text, never formulas |
| et-xmlfile | 2.0.0 | MIT | (openpyxl dependency) | |
| defusedxml | 0.7.1 | PSFL | Hardened XML parsing; openpyxl uses it automatically when installed | Declared explicitly in the `master` extra |

## Python: `server/` (po_server, Phase 1)

Verified 2026-12-03 from installed metadata. Already present in `.venv` (pulled in earlier by the benchmark
tooling); now declared in `server/pyproject.toml`.

| Package | Version | License | Use |
|---|---|---|---|
| fastapi | 0.141.1 | MIT | REST API, OpenAPI |
| starlette | 1.10.0 | BSD-3-Clause | (fastapi) middleware, static files |
| uvicorn | 0.52.4 | BSD-3-Clause | ASGI server |
| anyio, h11 | 4.16.0, 0.16.0 | MIT | (uvicorn / starlette) |
| httpx | 0.29.0 | BSD-3-Clause | dev only: FastAPI `TestClient` |

Database: Python's built-in `sqlite3` (SQLite 3.50.4, public domain). Uploads are read as a raw request body, so
`python-multipart` is not needed.

## Python: dev only

| Package | Version | License |
|---|---|---|
| pytest | 9.2.0 | MIT |
| ruff | 0.17.6 | MIT |

## Benchmark engines (step 0.9): installed 2026-12-02, **benchmark use only, not yet adopted**

Installed so the six candidate methods can be configured and compared. None is wired into `po_core`
yet. Adoption of any of them needs a decision record (ADR) and, where marked, legal review.

### Python packages (in `.venv`)

| Package | Version | License (from metadata) | Method |
|---|---|---|---|
| rapidocr | 3.10.0 | Apache-2.0 | 1. RapidOCR. PP-OCRv6 small det/rec ONNX models ship inside the wheel (no download) |
| onnxruntime | 1.32.0 | MIT | 1. RapidOCR runtime |
| python-doctr | 1.2.0 | Apache-2.0 | 2. docTR. Weights downloaded on first use to `~/.cache/doctr` (fast_base, crnn_vgg16_bn; 124 MB) |
| torch | 2.15.0 | Apache-2.0 AND BSD/MIT/Zlib/BSL-1.0/ISC (bundled) | 2. docTR (CPU) |
| torchvision | 0.29.2 | BSD | 2. docTR |
| opendataloader-pdf | 2.5.24 | Apache-2.0 | 4. OpenDataLoader PDF (bundled Java JAR) |
| docling, docling-ibm-models | 2.155.0, 4.0.5 | MIT | 4. OpenDataLoader hybrid backend (pulled in by the `[hybrid]` extra) |
| easyocr | 1.7.2 | Apache-2.0 | (hybrid extra; docling's default OCR) |
| transformers | 5.25.0 | Apache-2.0 | (hybrid extra) |
| opencv-python, opencv-python-headless | 5.1.0.95 | Apache-2.0 | (rapidocr / doctr / docling deps) |
| liteparse | 2.21.5 | Apache-2.0 | 5. LiteParse |
| numpy 2.5.5, shapely 2.2.0, scipy, scikit-image, pandas, … | | BSD/MIT family | (transitive) |
| psutil | 7.2.2 | BSD-3-Clause | (transitive) used by `bench/` for peak-RAM figures |

`po_core.documents.ocr` imports these engines lazily; none is a declared dependency of `core/`. Its deskew
step uses Pillow (a pdfplumber dependency) and numpy (present only via the engines). If an OCR engine is
adopted, numpy must be declared in an `ocr` extra.

The `[hybrid]` extra installed about 100 transitive packages (docling, easyocr, transformers, fastapi, uvicorn, …).
Do not add it to `core/pyproject.toml`; benchmark tooling only.

### Binaries and models (per-user, no admin)

| Component | Version | License | Location / notes |
|---|---|---|---|
| Tesseract OCR (UB-Mannheim build) | 5.4.0.20240606 | Apache-2.0 | `%LOCALAPPDATA%\Programs\Tesseract-OCR`. winget had no user-scope installer, so the NSIS installer was unpacked with 7-Zip (no admin). Languages: eng, osd |
| Tesseract `jpn.traineddata` (tesseract-ocr/tessdata, standard model) | main, 35.7 MB, sha256 6f416b90…159a | Apache-2.0 | Added 2026-12-02 into the Tesseract `tessdata` folder for Japanese POs (GLOBEX). Used as `-l eng+jpn` |
| Eclipse Temurin JRE | 21.0.13+2 | GPL-2.0 with Classpath Exception | `%LOCALAPPDATA%\Programs\temurin-jre21`. Used only via per-process `PATH`/`JAVA_HOME` for OpenDataLoader |
| Ollama | 0.40.19 | MIT (upstream repo; no licence file in the install folder) | `%LOCALAPPDATA%\Programs\Ollama` (winget, user scope). API on 127.0.0.1:11434 |
| Qwen3 4B (`qwen3:4b`, 2.5 GB) | ollama id 359d7dd4bcda | Apache-2.0 (verified with `ollama show --license`) | 6. LLM benchmark |
| OCRia-nano-1 (`ocria-nano@1.0.0`, 47.8 MB) | 1.0.0 | **OCRia-nano-1 Model License (modified Open RAIL-M), NOT open source** | `%LOCALAPPDATA%\liteparse\models\ocria-nano` (`lit models pull`) |

**OCRia-nano-1 licence: read before any use beyond the benchmark.** Attachment A §2(a)/(b) prohibits use
by an organisation with more than USD 2M revenue (or 2M funding) in the prior year, *except* personal use or
"Research Purposes". Research Purposes explicitly include "evaluating or benchmarking the Model" (§1(n)(ii)).
Using it in a production workflow for business operations is excluded unless a commercial licence is bought from
LlamaIndex. §2(c) also bars use in a "Competing Service". §9 reserves the right to restrict usage "remotely or
otherwise". **Status: allowed for the 0.9 benchmark only; production use requires a commercial licence and legal sign-off.**
Note: after the pull, LiteParse uses ocria-nano as its *default* OCR backend, so any LiteParse adapter must
set `ocr_backend` explicitly.

### Excluded

| Package | License | Status |
|---|---|---|
| PyMuPDF | AGPL-3.0 / commercial | **Excluded** unless approved (§5) |

## JavaScript: `web/` (Phase 1), installed 2026-12-03 with npm, exact versions in `web/package-lock.json`

| Package | Version | License | Shipped in the built app? |
|---|---|---|---|
| react, react-dom, scheduler | 19.3.1 / 0.28 | MIT | **yes** |
| pdfjs-dist | 6.5.438 | Apache-2.0 | **yes**: PDF page rendering + its web worker (step 1.7 spike, ADR-006) |
| @tanstack/react-table, @tanstack/table-core | 9.3.1 | MIT | **yes**: line grid (ADR-006) |
| @tanstack/react-store, @tanstack/store, use-sync-external-store | 0.11.x, 1.7.0 | MIT | **yes** (react-table deps) |
| @napi-rs/canvas | 1.2.1 | MIT | no: optional pdfjs-dist dependency for Node.js only, not bundled |
| vite | 8.4.1 | MIT | no, build tool |
| @vitejs/plugin-react | 6.3.1 | MIT | no |
| typescript | 7.0.2 | Apache-2.0 | no |
| @types/react, @types/react-dom | 19.3.x | MIT | no |
| rolldown, oxc, fdir, picomatch, ... (transitive) | | MIT / ISC / BSD-3-Clause | no |
| lightningcss | 1.33.0 | **MPL-2.0** | no: CSS minifier used by Vite at build time. MPL is file-level copyleft; it only matters if its own files are modified and distributed. Acceptable for build use |

`npm audit`: 0 vulnerabilities at install.


# Installation and operation guide

For the person who installs and runs PO/SO Intelligence on a Windows PC. No administrator rights are needed: every
component installs into the user profile. The app runs on one PC and is used in a browser on that same PC.

## 1. Requirements

| Item | Needed | Notes |
|---|---|---|
| Windows 10/11, 64-bit | yes | Tested on Windows 11, Intel Core Ultra 5, 16 GB RAM, no GPU |
| Python 3.14 (3.12 or newer) | yes | python.org installer, "Install for me only" |
| Node.js 24 | to build the web UI | Not needed at run time once `web/dist` is built |
| Disk | ~2 GB + documents | OCR models ~200 MB; Qwen3 4B ~2.5 GB |
| Tesseract 5.4 or RapidOCR | only for scanned POs | OCR is off by default |
| Ollama + Qwen3 4B | only for LLM assistance | Off by default |

## 2. Install

From a copy of the repository (for example unpacked to `C:\Users\<you>\POSO`), in PowerShell:

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e "core[pdf,master]" -e "server"
cd web; npm ci; npm run build; cd ..
.\.venv\Scripts\po-server.exe migrate
```

Optional components:

```powershell
.\.venv\Scripts\python.exe -m pip install -e "server[ocr]"   # RapidOCR for scanned POs
# Tesseract instead: install it per user, then set PO_TESSERACT_EXE if it is not on PATH
# LLM: install Ollama per user, then:  ollama pull qwen3:4b
```

Installing needs the network (Python packages, npm, models). **Running does not.**

## 3. Start and stop

```powershell
.\.venv\Scripts\po-server.exe serve
```

Open http://127.0.0.1:8000. Stop with Ctrl+C in the PowerShell window. The server starts one worker process for
document processing; it is stopped with the server.

## 4. Settings

Settings are environment variables, set before `serve` (for example `$env:PO_OCR_ENGINE = "rapidocr"`). Defaults are
safe: loopback only, no OCR, no LLM, no network.

| Setting | Default | Meaning |
|---|---|---|
| `PO_DATA_DIR` | `data` in the app folder | Database, stored originals, exports |
| `PO_PORT` | 8000 | The host is always 127.0.0.1 |
| `PO_OCR_ENGINE` | `none` | `rapidocr` or `tesseract` to read scanned POs |
| `PO_LLM_ENGINE` | `none` | `ollama` turns on LLM assistance; `PO_LLM_MODEL` (`qwen3:4b`), `PO_LLM_URL` (loopback only), `PO_LLM_TIMEOUT_S` (900) |
| `PO_TASK_TIMEOUT_S` | 600 | A document task is stopped after this many seconds (and retried once) |
| `PO_MAX_UPLOAD_BYTES` | 25 MB | |
| `PO_ALLOW_BLOCKING_OVERRIDE` | off | When on, an approver may override a blocking issue with a reason (§27 #11 is open) |
| `PO_RETENTION_DAYS` | not set | Period used by `retention-report` (§27 #13 is open) |

Do not run OCR and the LLM at the same time on a 16 GB PC.

## 5. Offline checklist (§23.5 #15)

Run once on the target PC after installing, and after every update:

1. Disconnect the network (Wi-Fi off, cable out, or disable the adapter).
2. Start the server; open http://127.0.0.1:8000. The health badge in the page header shows the worker running.
3. Upload a synthetic or real PO for a customer with an approved profile; it is processed.
4. Correct one cell, approve the order, export it with a template; open the export file.
5. If OCR or the LLM is used: process a scanned PO and ask for an LLM proposal (Ollama runs locally).
6. Reconnect the network. Record the date and result in the run log.

## 6. Backup and restore

Everything that matters is in the data directory: the database (orders, corrections, profiles, master data,
templates, audit log), the stored originals and the export files.

```powershell
.\.venv\Scripts\po-server.exe backup D:\Backups\poso-2026-12-04          # safe while the server runs
.\.venv\Scripts\po-server.exe verify-backup D:\Backups\poso-2026-12-04   # checks every file's SHA-256
```

The backup folder must be new or empty. Copy backups off the PC (the app does not schedule or encrypt them).

To restore (for example onto a new PC):

1. Stop the server.
2. Point `PO_DATA_DIR` at a new, empty folder (restore never overwrites existing data).
3. `.\.venv\Scripts\po-server.exe restore D:\Backups\poso-2026-12-04`: the backup is verified first, then the
   database is integrity-checked and upgraded to the installed version.
4. Start the server and open a recently approved order to confirm.

Retention: `po-server retention-report --days 365` lists the rejected, failed and test-mode documents and the export
files older than the period. Nothing is deleted; approved orders, the audit log and the export log are never listed.

## 7. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `serve` stops with "is not a loopback address" | `PO_HOST` was set to another address. Remove it; network access needs authentication first (§20) |
| Browser shows "Invalid host header" | Open `http://127.0.0.1:8000` or `http://localhost:8000`, not the PC's name or IP |
| Page is blank / 404 on `/` | `web/dist` is missing: run `npm run build` in `web/` |
| Upload refused | Wrong type (only PDF, PNG, JPEG, TIFF, checked by content), empty, over 25 MB or over 200 pages |
| Upload refused: "no approved profile" | Production uploads need an approved profile version; use test mode or approve the profile |
| Document `failed` | The PDF could not be read (corrupt, password-protected) or the task timed out twice. The task's error is on the document page |
| Page "needs OCR" (blocking issue) | Scanned page and `PO_OCR_ENGINE=none`. Set an OCR engine and reprocess |
| Health shows worker `broken` | The worker died repeatedly (for example out of memory). Restart the server; close other programs; do not run OCR and the LLM together |
| LLM panel says the LLM is off | `PO_LLM_ENGINE` is not `ollama`, or Ollama is not running (`ollama serve`, then `ollama list` shows `qwen3:4b`) |
| LLM request times out | The first call loads the model (30–60 s); a page takes 25–120 s on CPU. Raise `PO_LLM_TIMEOUT_S` only if needed |
| Export fails naming a line | A quantity does not convert to a whole number of the template's unit under its rounding policy, or master data is missing. Fix master data or the template's policy |
| `restore` refuses: "already has data" | Restore only into an empty data directory (`PO_DATA_DIR`) |
| `verify-backup` reports a hash mismatch | That backup is damaged; use another one |

Logs are in `<data dir>\logs\` (`server.log`, `worker.log`). They contain ids, codes and timings, not document
contents, and can be shared with support.

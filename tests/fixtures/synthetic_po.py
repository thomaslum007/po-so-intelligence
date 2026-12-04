"""Writes a synthetic PO PDF for the TESTCO fixture profile. Invented data, no PDF library needed.

One page by default; with ``lines_per_page`` the lines run over several pages, each page repeating the page header
and the table header (or, with ``repeat_header=False``, continuation pages carry only rows). The total is printed on
the last page."""

from __future__ import annotations

from pathlib import Path

LINES = [("TC-100", "S", "1,200"), ("TC-100", "M", "800"), ("TC-200", "L", "500")]


def write_po(path: Path, po_number: str = "T-1001", total: str = "2,500", lines=LINES, after_total=(),
             lines_per_page: int | None = None, repeat_header: bool = True) -> Path:
    chunks = [lines[i:i + lines_per_page] for i in range(0, len(lines), lines_per_page)] if lines_per_page \
        else [lines]
    pages = []
    for n, chunk in enumerate(chunks):
        items: list[tuple[float, float, str]] = []
        if n == 0 or repeat_header:
            items += [(40, 800, "SYNTHETIC TEST CUSTOMER"), (40, 770, "PO NO."), (110, 770, po_number),
                      (40, 755, "DATE"), (110, 755, "2026-12-01"),
                      (40, 700, "ITEM"), (200, 700, "SIZE"), (300, 700, "QTY")]
        y = 680.0 if n == 0 or repeat_header else 800.0
        for code, size, qty in chunk:
            items += [(40, y, code), (200, y, size), (300, y, qty)]
            y -= 20
        if n == len(chunks) - 1:
            items += [(40, y, "TOTAL"), (300, y, total)]
            for code, size, qty in after_total:  # rows printed below the total (e.g. a second block)
                y -= 20
                items += [(40, y, code), (200, y, size), (300, y, qty)]
        pages.append("\n".join(f"BT /F1 10 Tf {x} {yy} Td ({t}) Tj ET" for x, yy, t in items).encode())

    # objects: 1 catalog, 2 pages, 3 font, then (page, content) pairs
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, content in enumerate(pages):
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
                    f"/Contents {5 + 2 * i} 0 R >>".encode())
        objs.append(b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets)
    out += f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))
    return path

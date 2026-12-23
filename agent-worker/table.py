"""table — прочитать выписку/таблицу как текст (для агента на сервере; Read не открывает xlsx).

    python3 /app/table.py <файл> [лист]   — xlsx/xlsm (openpyxl), xls (xlrd), csv, txt 1CClientBankExchange (cp1251)
Печатает листы построчно, ячейки через TAB. Только чтение.
"""
from __future__ import annotations

import sys
from pathlib import Path


def cell(v) -> str:
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%d.%m.%Y")
    return str(v).replace("\t", " ").replace("\n", " ")


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    p, want = Path(sys.argv[1]), (sys.argv[2] if len(sys.argv) > 2 else None)
    ext = p.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        for ws in wb.worksheets:
            if want and ws.title != want:
                continue
            print(f"=== лист: {ws.title}")
            # Банки (ForteBank report_acc_statement) пишут в лист <dimension ref="A1">; read_only ему верит
            # и отдаёт одну ячейку вместо всей выписки. Сброс — размер считается по фактическим строкам.
            ws.reset_dimensions()
            for row in ws.iter_rows(values_only=True):
                if any(v is not None for v in row):
                    print("\t".join(cell(v) for v in row))
        return 0
    if ext == ".xls":
        import xlrd
        wb = xlrd.open_workbook(p)
        for sh in wb.sheets():
            if want and sh.name != want:
                continue
            print(f"=== лист: {sh.name}")
            for r in range(sh.nrows):
                vals = sh.row_values(r)
                if any(str(v).strip() for v in vals):
                    print("\t".join(cell(v) for v in vals))
        return 0
    raw = p.read_bytes()
    for enc in ("utf-8", "cp1251"):
        try:
            print(raw.decode(enc))
            return 0
        except UnicodeDecodeError:
            continue
    print(raw.decode("utf-8", errors="replace"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

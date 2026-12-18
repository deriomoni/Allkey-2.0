"""nbrk — официальные курсы Национального банка РК на дату (для агента на сервере).

    python3 /app/nbrk.py <ДД.ММ.ГГГГ> [валюта]  — печатает «КОД курс_за_1_единицу (курс за quant)»
Источник — nationalbank.kz/rss/get_rates.cfm (на выходные НБ РК курс не публикует — брать последний рабочий день).
"""
from __future__ import annotations

import sys
import urllib.request
import xml.etree.ElementTree as ET


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    d, want = sys.argv[1], (sys.argv[2].upper() if len(sys.argv) > 2 else None)
    url = f"https://nationalbank.kz/rss/get_rates.cfm?fdate={d}"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "allkey-agent"}), timeout=30) as r:
        root = ET.fromstring(r.read())
    print(f"дата: {root.findtext('date') or d}")
    for it in root.iter("item"):
        code = (it.findtext("title") or "").strip()
        if want and code != want:
            continue
        rate = float((it.findtext("description") or "0").replace(",", "."))
        quant = int(it.findtext("quant") or 1)
        print(f"{code} {rate / quant:.6f} ({rate} за {quant})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

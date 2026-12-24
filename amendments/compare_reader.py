"""Qué artículos cambian al tocar el lector de PDF. No usa la base.

python amendments/compare_reader.py data/article_body_before.py [--textos]
"""

import importlib.util
import sys
from pathlib import Path

from leyes_pe.ingestion import article_body as now

TEXTS = Path(__file__).resolve().parent.parent / "data" / "extracted_text"


def load(archive: str):
    spec = importlib.util.spec_from_file_location("article_body_before", archive)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    before = load(sys.argv[1])
    folder = max(TEXTS.iterdir(), key=lambda d: d.stat().st_mtime)
    new = lost = 0
    for archive in sorted(folder.glob("*.txt")):
        text = archive.read_text(encoding="utf-8")
        old = [(a.number, a.text) for a in before.parse_article_body(text)]
        new_one = [(a.number, a.text) for a in now.parse_article_body(text)]
        if old == new_one:
            continue
        more = [n for n, _ in new_one if n not in {v for v, _ in old}]
        less = [v for v, _ in old if v not in {n for n, _ in new_one}]
        new, lost = new + len(more), lost + len(less)
        print(f"{archive.name[:8]} {' '.join(text[:80].split())}")
        print(f"   aparecen {len(more)}: {more[:12]}   desaparecen {len(less)}: {less[:12]}")
        if "--textos" in sys.argv:
            for number, body in new_one:
                if (number, body) not in old:
                    print(f"      {number}: {body[:70]!r} … {body[-50:]!r}")
    print(f"{new} artículos que aparecen, {lost} que desaparecen")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

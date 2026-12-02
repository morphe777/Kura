"""Seuils de couverture (définition de « fini ») : ≥ 90 % sur les modules critiques.

Usage : python tests/check_coverage.py .coverage.json
"""

from __future__ import annotations

import json
import sys

CRITICAL = {
    # politique / garde de chemin / authentification
    "src/kura/policy.py": 90.0,
    "src/kura/paths.py": 90.0,
    "src/kura/auth.py": 90.0,
    # vault et chemin d'écriture
    "src/kura/vault.py": 90.0,
    "src/kura/operations.py": 90.0,
    "src/kura/frontmatter.py": 90.0,
    "src/kura/markdown.py": 90.0,
    "src/kura/gitwriter.py": 90.0,
}
TOTAL_MIN = 85.0


def main(path: str) -> int:
    data = json.load(open(path))
    files = data["files"]
    failed = False
    for name, minimum in CRITICAL.items():
        entry = files.get(name)
        pct = entry["summary"]["percent_covered"] if entry else 0.0
        ok = pct >= minimum
        failed |= not ok
        print(f"{'OK  ' if ok else 'FAIL'} {name:<28} {pct:6.2f} % (min {minimum:.0f} %)")
    total = data["totals"]["percent_covered"]
    ok = total >= TOTAL_MIN
    failed |= not ok
    print(f"{'OK  ' if ok else 'FAIL'} {'TOTAL':<28} {total:6.2f} % (min {TOTAL_MIN:.0f} %)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ".coverage.json"))

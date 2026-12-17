"""Run every end-to-end failure scenario and write the result table.

python scripts/run_scenarios.py
"""

import argparse
import json
import sys
from pathlib import Path

from sentineldata.local.scenarios import SCENARIOS, run_scenario

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--out", type=Path, default=Path("docs/results"))
args = parser.parse_args()

results = []
for name in SCENARIOS:
    result = run_scenario(name)
    results.append({k: v for k, v in result.items() if k != "calls"})
    print(f"{'PASS' if result['passed'] else 'FAIL'}  {name}  ({result['seconds']} s)")
    for check in result["checks"]:
        print(f"      {'ok ' if check['ok'] else 'NOT'} {check['check']}")
passed = sum(r["passed"] for r in results)
print(f"\n{passed} of {len(results)} scenarios passed, {sum(len(r['checks']) for r in results)} checks")
args.out.mkdir(parents=True, exist_ok=True)
(args.out / "scenarios.json").write_text(json.dumps(results, indent=1))
sys.exit(passed != len(results))

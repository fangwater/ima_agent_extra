"""Rebuild every printed-analyst attribution table from source PDFs. One command, no model calls.

    python -m agent.run_attribution data/agent_improvements/<run> --years 2024 2025 2026 [--apply]

Order matters: publishers first, then rosters and sections, lasting identities, inference, import, teams. Each step is
transactional and repeatable; the chain stops at the first failure. Export separately with
``cn-futures-views-exporter rebuild --full`` because identities are global across years.
"""

import argparse
import subprocess
import sys

from .paths import ROOT


def steps(directory, years, apply):
    flag = ["--apply"] if apply else []
    return [
        ["agent.printed_institutions", *flag],
        ["agent.run_printed_analysts", directory, "--years", *years, "--workers", "48"],
        ["agent.printed_identities", directory, "--years", *years],
        ["agent.infer_team_analysts", directory, "--years", *years],
        ["agent.import_printed_analysts", directory, *flag],
        ["agent.team_signatures", directory, *flag],
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--years", nargs="+", required=True)
    parser.add_argument("--apply", action="store_true")
    opt = parser.parse_args()
    for step in steps(opt.directory, opt.years, opt.apply):
        print("==", *step, flush=True)
        subprocess.run([sys.executable, "-u", "-m", *step], cwd=ROOT, check=True)


if __name__ == "__main__":
    main()

"""Score the priority attributes against a hand-checked workbook.

    python scripts/evaluate_attributes.py --truth checked.xlsx --output data/projects/<p>/output/<p>_import_*.xlsx

Rows are matched on drone_image_reference. Use a truth sheet that a person actually checked against
the photos: sheets filled with fixed defaults will give meaningless scores.
"""
import argparse
import warnings

import openpyxl

FIELDS = ["no_of_circuits", "no_of_insulators", "insulator_type", "cross_arm_type", "tree_encroachment"]
warnings.filterwarnings("ignore")


def load(path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb["Sites"] if "Sites" in wb.sheetnames else wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = [str(h).strip() for h in next(rows)]
    records = (dict(zip(header, r)) for r in rows)
    return {str(r["drone_image_reference"]).strip(): r for r in records if r.get("drone_image_reference")}


def clean(value):
    text = "" if value is None else str(value).strip().lower()
    return text[:-2] if text.endswith(".0") else text


parser = argparse.ArgumentParser()
parser.add_argument("--truth", required=True)
parser.add_argument("--output", required=True)
args = parser.parse_args()
truth, output = load(args.truth), load(args.output)
common = sorted(set(truth) & set(output))
print(f"matched poles: {len(common)} (truth {len(truth)}, output {len(output)})")
print(f"{'attribute':<20}{'labelled':>9}{'answered':>10}{'correct':>9}{'accuracy of answered':>23}")
for field in FIELDS:
    labelled = [k for k in common if clean(truth[k].get(field))]
    answered = [k for k in labelled if clean(output[k].get(field)) not in ("", "not visible")]
    correct = sum(clean(truth[k][field]) == clean(output[k][field]) for k in answered)
    score = f"{correct / len(answered):.1%}" if answered else "-"
    print(f"{field:<20}{len(labelled):>9}{len(answered):>10}{correct:>9}{score:>23}")

"""Make blank copies of real templates: same header, styles, widths and Instructions; no data rows.

    python scripts/build_templates.py <filled.xlsx> templates/LT_template.xlsx
"""
import sys

import openpyxl

src, dst = sys.argv[1], sys.argv[2]
wb = openpyxl.load_workbook(src)
keep = {"Sites", "Instructions"}
for name in wb.sheetnames:
    if name not in keep:
        del wb[name]
ws = wb["Sites"]
if ws.max_row > 1:
    ws.delete_rows(2, ws.max_row - 1)
wb.save(dst)
print(f"{dst}: {ws.max_column} columns")

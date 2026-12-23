import openpyxl

from app import pipeline
from app.modules.excel import merge_connections
from app.modules.ingest import ingest_folder


def test_links_from_team_logic_reach_the_excel(project, samples):
    ingest_folder(project, samples)
    pipeline.run_pipeline(project, use_vlm=False)
    links = project.db.get_state("connections")
    assert links["POLE_001"]["end_point"]["value"] == "Yes"
    assert links["POLE_002"]["end_point"]["value"] == "No"
    assert links["POLE_002"]["adjacent_pole_id_prev"]["value"] == "POLE_001"
    assert list((project.output / "connections").glob("*_links.csv"))
    out = pipeline.statistics(project)["outputs"]["import"]
    ws = openpyxl.load_workbook(project.output / out)["Sites"]
    head = [c.value for c in ws[1]]
    assert ws.cell(2, head.index("end_point") + 1).value == "Yes"
    assert ws.cell(3, head.index("adjacent_pole_id_prev") + 1).value == "POLE_001"


def test_disagreement_is_flagged_and_manual_wins():
    link = {"cut_point": {"value": "No", "review": 0, "confidence": 0.9, "remarks": "x"}}
    seen = {"cut_point": {"value": "Yes", "origin": "vlm"}}
    assert merge_connections(seen, link)["cut_point"]["review"] == 1
    manual = {"cut_point": {"value": "Yes", "origin": "manual"}}
    assert merge_connections(manual, link)["cut_point"]["value"] == "Yes"

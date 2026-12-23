from app.modules.schema import load_schema
from app.modules.vlm.extractor import check_consistency, merge_readings
from conftest import LT, ROOT

FIVE = {"no_of_circuits", "no_of_insulators", "insulator_type", "cross_arm_type", "tree_encroachment", "cut_point", "end_point"}


def row(value, confidence=0.9, review=0):
    return {"value": value, "confidence": confidence, "review": review, "remarks": "r"}


def test_priority_attributes_are_configured():
    schema = load_schema(LT, ROOT / "config" / "attributes.yaml")
    assert {a.name for a in schema.attributes if a.priority} == FIVE
    assert all(a.guide for a in schema.attributes if a.priority)


def test_two_readings():
    assert merge_readings(row("5"), row("5", 0.8))["confidence"] == 0.8
    split = merge_readings(row("5"), row("4"))
    assert split["value"] == "" and split["review"] == 1 and "'5' vs '4'" in split["remarks"]
    partial = merge_readings(row("Not Visible", 0, 1), row("Pin"))
    assert partial["value"] == "Pin" and partial["review"] == 1


def test_consistency_flags_without_changing_values():
    rows = {"no_of_insulators": row("2"), "no_of_circuits": row("1"), "insulator_type": row("Pin"),
            "number_of_cross_arms": row("0"), "cross_arm_type": row("Angle")}
    check_consistency(rows)
    assert all(rows[n]["review"] for n in ("no_of_insulators", "no_of_circuits", "cross_arm_type"))
    assert rows["no_of_insulators"]["value"] == "2" and not rows["insulator_type"]["review"]

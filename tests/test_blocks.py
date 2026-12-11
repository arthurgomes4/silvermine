import json

from silvermine.blocks import (
    ImageBlock,
    Provenance,
    TableBlock,
    TextBlock,
    blocks_to_markdown,
    to_record,
)

PROV = Provenance(ground_truth="ground_truth/pages/doc--abc.pdf", page=3)


def test_text_record():
    record = to_record(TextBlock("b0001", "Hello.", 2, PROV))
    assert record["block_id"] == "b0001"
    assert record["type"] == "text"
    assert record["text"] == "Hello."
    assert record["heading_level"] == 2
    assert record["provenance"] == {"ground_truth": PROV.ground_truth, "page": 3}
    json.dumps(record)


def test_table_record():
    record = to_record(TableBlock("b0002", [["A", "B"], ["1", "2"]], PROV, ["T"]))
    assert record["type"] == "table"
    assert record["header_path"] == ["T"]
    json.dumps(record)


def test_image_record():
    record = to_record(ImageBlock("b0003", PROV, asset_path="assets/x.png", caption="cap", alt_text="alt", nearby_text="near"))
    assert record["type"] == "image"
    assert record["error"] is None
    json.dumps(record)


def test_markdown_text_and_heading():
    blocks = [TextBlock("b1", "Title", 2, PROV), TextBlock("b2", "Body text.", None, PROV)]
    assert blocks_to_markdown(blocks) == "## Title\n\nBody text.\n"


def test_markdown_table():
    block = TableBlock("b1", [["Year", "Cap"], ["2026", "120 GW"]], provenance=PROV)
    assert blocks_to_markdown([block]) == (
        "| Year | Cap |\n|---|---|\n| 2026 | 120 GW |\n"
    )


def test_markdown_table_pads_and_escapes():
    block = TableBlock("b1", [["A|B"], ["x", "y"]], provenance=PROV)
    assert blocks_to_markdown([block]) == "| A\\|B |  |\n|---|---|\n| x | y |\n"


def test_markdown_image_and_failure():
    ok = ImageBlock("b1", PROV, asset_path="assets/a.png", caption="Cap")
    broken = ImageBlock("b2", PROV, alt_text="alt", error="download failed")
    assert blocks_to_markdown([ok, broken]) == "![Cap](assets/a.png)\n\n![alt]()\n"

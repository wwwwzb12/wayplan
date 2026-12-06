from copy import deepcopy
import csv
import json

import pytest

from routepilot.importing import DataImportError, load_bundle, parse_bundle, validate_dataset
from tests.data_fixtures import dataset


def test_json_import_validates_concrete_overnight_times(tmp_path):
    path = tmp_path / "data.json"
    path.write_text(json.dumps(dataset(), ensure_ascii=False), encoding="utf-8-sig")
    bundle = load_bundle(path)
    validate_dataset(bundle)
    assert bundle.source["is_simulated"] is True
    assert bundle.tables["stops"][1]["arrival"].startswith("2026-10-19")


def test_csv_bundle_matches_json_bundle_including_bom(tmp_path):
    payload = dataset()
    for table, records in {"source": [payload["source"]], **{k: v for k, v in payload.items()
                                                           if isinstance(v, list)}}.items():
        if not records:
            continue
        with (tmp_path / f"{table}.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(records[0]))
            writer.writeheader()
            writer.writerows(records)
    assert load_bundle(tmp_path) == parse_bundle(payload)


@pytest.mark.parametrize("table,field,value", [
    ("stations", "city", ""), ("stops", "sequence", -1),
    ("stops", "arrival", "2026-10-19T01:00:00"),
    ("offers", "fare", 1.5), ("offers", "fare", "NaN"), ("offers", "fare", "1.001"),
    ("offers", "availability", "YES"), ("offers", "source_id", "another-source"),
    ("runs", "operating_date", "2026-99-99"), ("stations", "valid_until", "2026-10-16T00:00:00+08:00"),
])
def test_bad_rows_have_structured_errors(table, field, value):
    payload = dataset()
    payload[table][0][field] = value
    with pytest.raises(DataImportError) as error:
        parse_bundle(payload)
    assert error.value.issues[0]["table"] == table
    assert error.value.issues[0]["row"] == 1


def test_missing_fields_are_collected_and_missing_inventory_is_unknown():
    payload = dataset()
    del payload["stations"][0]["name"]
    del payload["runs"][0]["train_code"]
    with pytest.raises(DataImportError) as error:
        parse_bundle(payload)
    assert len(error.value.issues) == 2
    payload = dataset()
    del payload["offers"][0]["availability"]
    assert parse_bundle(payload).tables["offers"][0]["availability"] == "UNKNOWN"


@pytest.mark.parametrize("mutate", [
    lambda p: p["stops"][1].update(arrival="2026-10-18T01:00:00+08:00"),
    lambda p: p["runs"][0].update(operating_date="2026-10-19"),
    lambda p: p["stops"][1].update(sequence=9),
    lambda p: p["offers"][0].update(destination_sequence=99),
    lambda p: p["stops"][1].update(station_id="missing"),
])
def test_relational_and_time_validation(mutate):
    payload = deepcopy(dataset())
    mutate(payload)
    with pytest.raises(ValueError):
        validate_dataset(parse_bundle(payload))


def test_repeated_json_field_and_repeated_csv_header_are_rejected(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
    with pytest.raises(DataImportError, match="字段重复"):
        load_bundle(path)
    directory = tmp_path / "csv"
    directory.mkdir()
    (directory / "source.csv").write_text("id,id\nx,x\n", encoding="utf-8")
    with pytest.raises(DataImportError, match="表头|列名"):
        load_bundle(directory)

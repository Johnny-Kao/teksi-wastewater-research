"""Research-only native DSS partial-export differential for #745."""
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest
from sqlalchemy.exc import IntegrityError
from .test_interlis import TestInterlis, TEST_DATASET_DSS, TEST_DATASET_ORGANISATIONS
from teksi_wastewater.interlis import config
from teksi_wastewater.interlis.interlis_importer_exporter import InterlisImporterExporter
from teksi_wastewater.utils.database_utils import DatabaseUtils

FIELDS = (
    ("fk_special_building_rw_planned", "sbw_rw_geplantref"),
    ("fk_special_building_rw_current", "sbw_rw_istref"),
    ("fk_special_building_ww_planned", "sbw_sw_geplantref"),
    ("fk_special_building_ww_current", "sbw_sw_istref"),
)

def local(tag):
    return tag.rsplit("}", 1)[-1].rsplit(".", 1)[-1].lower()

def objects(path, cls):
    found = [e for e in ET.parse(path).getroot().iter()
             if local(e.tag) == cls and "TID" in e.attrib]
    assert len({e.attrib["TID"] for e in found}) == len(found)
    return {e.attrib["TID"]: e for e in found}

class TestIssue745(TestInterlis):
    def test_issue745_native_differential(self):
        io = InterlisImporterExporter()
        io.interlis_import(xtf_file_input=self._get_data_filename(TEST_DATASET_ORGANISATIONS))
        io = InterlisImporterExporter()
        io.interlis_import(xtf_file_input=self._get_data_filename(TEST_DATASET_DSS))
        ca = "ch080qwzEZ001008"
        included = "ch080qwzSK000001"
        excluded = "ch080qwzSK000002"
        with DatabaseUtils.PsycopgConnection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT obj_id, fk_pwwf_wastewater_node FROM tww_od.log_card WHERE obj_id IN (%s,%s)", (included, excluded))
                nodes = dict(cur.fetchall())
                assert set(nodes) == {included, excluded}
                assert nodes[included] and nodes[excluded] and nodes[included] != nodes[excluded]
                cur.execute("UPDATE tww_od.catchment_area SET fk_wastewater_networkelement_rw_planned=%s WHERE obj_id=%s", (nodes[included], ca))
                assert cur.rowcount == 1
            conn.commit()
        selection = [nodes[included]]
        def set_refs(values):
            with DatabaseUtils.PsycopgConnection() as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE tww_od.catchment_area SET " + ", ".join(f"{name}=%s" for name, _ in FIELDS) + " WHERE obj_id=%s", (*values, ca))
                    assert cur.rowcount == 1
                conn.commit()

        def export(label, ids=None):
            requested = Path(self._get_output_filename(f"issue745-{label}.xtf"))
            output = requested.with_name(f"{requested.stem}_{config.MODEL_NAME_DSS}.xtf")
            io.interlis_export(xtf_file_output=str(requested),
                               export_models=[config.MODEL_NAME_DSS],
                               selected_ids=ids, user_interaction=False)
            assert output.is_file(), output
            return output

        set_refs([excluded] * 4)
        full = export("full")
        full_ca = objects(full, "einzugsgebiet")[ca]
        full_cards = objects(full, "stammkarte")
        assert excluded in full_cards
        full_refs = {local(e.tag): e.attrib.get("REF") for e in full_ca}
        assert all(full_refs.get(role) == excluded for _, role in FIELDS), full_refs
        print("ISSUE745 FULL CONTROL OK", flush=True)

        set_refs([None] * 4)
        control = export("null-control", selection)
        assert ca in objects(control, "einzugsgebiet")
        assert included in objects(control, "stammkarte")
        assert excluded not in objects(control, "stammkarte")
        print("ISSUE745 NULL CONTROL OK", flush=True)

        set_refs([included] * 4)
        selected = export("selected-control", selection)
        refs = {local(e.tag): e.attrib.get("REF") for e in objects(selected, "einzugsgebiet")[ca]}
        assert all(refs.get(role) == included for _, role in FIELDS), refs
        print("ISSUE745 SELECTED CONTROL OK", flush=True)

        reproduced = []
        for i, (_, role) in enumerate(FIELDS):
            values = [None] * 4
            values[i] = excluded
            set_refs(values)
            try:
                export(role, selection)
            except IntegrityError as exc:
                constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
                expected = f"einzugsgebiet_{role}_fkey"
                assert constraint == expected, (constraint, expected)
                reproduced.append(role)
                print(f"ISSUE745 RED {role}: {constraint}", flush=True)
            else:
                pytest.fail(f"Expected original #745 FK violation for {role}")
        assert len(reproduced) == 4
        print("ISSUE745 BASELINE REPRODUCED 4/4", flush=True)

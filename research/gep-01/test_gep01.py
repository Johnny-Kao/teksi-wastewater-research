"""GEP-01 native integration probe against the pinned upstream DSS fixture.

No production source is changed. Restore fixture links in the database only
to isolate the export leg from the import omission.
"""
import xml.etree.ElementTree as ET
from pathlib import Path

from .test_interlis import TestInterlis, TEST_DATASET_DSS, TEST_DATASET_ORGANISATIONS
from teksi_wastewater.interlis import config
from teksi_wastewater.interlis.interlis_importer_exporter import InterlisImporterExporter
from teksi_wastewater.utils.database_utils import DatabaseUtils


def local(tag):
    return tag.rsplit("}", 1)[-1]


def cards(path):
    return {
        e.attrib["TID"]: e
        for e in ET.parse(path).getroot().iter()
        if local(e.tag).rsplit(".", 1)[-1].lower() == "stammkarte"
        and "TID" in e.attrib
    }


def relation_map(records, role):
    return {
        tid: next(
            (child.attrib["REF"] for child in obj
             if local(child.tag) == role and "REF" in child.attrib),
            None,
        )
        for tid, obj in records.items()
    }


class TestGep01(TestInterlis):
    def test_log_card_roundtrip(self):
        input_file = self._get_data_filename(TEST_DATASET_DSS)
        records = cards(input_file)
        role = "Naechstes_SBWRef"
        expected = relation_map(records, role)
        main = relation_map(records, "HauptbauwerkRef")
        self.assertTrue(any(ref is None for ref in expected.values()))
        self.assertTrue(any(ref is not None for ref in main.values()))
        linked = {tid: ref for tid, ref in expected.items() if ref is not None}
        self.assertTrue(any(tid != ref for tid, ref in linked.items()), linked)
        print("XTF role:", role, "links:", linked, flush=True)

        io = InterlisImporterExporter()
        io.interlis_import(xtf_file_input=self._get_data_filename(TEST_DATASET_ORGANISATIONS))
        io = InterlisImporterExporter()
        io.interlis_import(xtf_file_input=input_file)

        with DatabaseUtils.PsycopgConnection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT obj_id, fk_next_special_building FROM tww_od.log_card")
                actual = {str(tid): str(ref) if ref is not None else None
                          for tid, ref in cur.fetchall()}
                self.assertTrue(set(expected) <= set(actual), "Fixture cards missing after import")
                import_mismatches = {tid: (ref, actual[tid])
                                     for tid, ref in expected.items() if actual[tid] != ref}
                print("IMPORT mismatches (expected, actual):", import_mismatches, flush=True)
                cur.execute("SELECT obj_id, fk_main_structure FROM tww_od.log_card")
                actual_main = {str(tid): str(ref) if ref is not None else None for tid, ref in cur.fetchall()}
                self.assertEqual({tid: actual_main[tid] for tid in main}, main)
                # Restore source links only in this isolated test database
                # so that export has the correct input even on broken import.
                for tid, (ref, _) in import_mismatches.items():
                    cur.execute(
                        "UPDATE tww_od.log_card SET fk_next_special_building=%s WHERE obj_id=%s",
                        (ref, tid),
                    )
            conn.commit()

        output_file = self._get_output_filename("gep-01-export.xtf")
        io.interlis_export(
            xtf_file_output=output_file,
            export_models=[config.MODEL_NAME_DSS],
            logs_next_to_file=True,
            user_interaction=False,
        )
        requested = Path(output_file)
        exported_file = requested.with_name(f"{requested.stem}_{config.MODEL_NAME_DSS}{requested.suffix}")
        self.assertTrue(exported_file.is_file(), f"Export did not produce {exported_file}")
        exported = cards(exported_file)
        self.assertTrue(set(expected) <= set(exported), "Fixture cards missing after export")
        actual_export = relation_map(exported, role)
        export_mismatches = {tid: (ref, actual_export[tid])
                             for tid, ref in expected.items() if actual_export[tid] != ref}
        print("EXPORT mismatches (expected, actual):", export_mismatches, flush=True)
        self.assertEqual({tid: relation_map(exported, "HauptbauwerkRef")[tid] for tid in main}, main)
        print(f"GEP01 DIFFERENTIAL import={len(import_mismatches)} export={len(export_mismatches)}", flush=True)
        self.assertEqual(
            (import_mismatches, export_mismatches), ({}, {}),
            "DSS log-card relationship must survive both import and export",
        )

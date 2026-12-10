"""Native research regression for minimal DSS dependency validation."""
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import pytest

from .test_interlis import TestInterlis, TEST_DATASET_DSS, TEST_DATASET_ORGANISATIONS
from .test_issue745_research import FIELDS, local, objects
from teksi_wastewater.interlis import config
from teksi_wastewater.interlis.interlis_importer_exporter import InterlisImporterExporter
from teksi_wastewater.interlis.interlis_model_mapping.interlis_exporter_to_intermediate_schema import (
    InterlisExporterToIntermediateSchema,
)
from teksi_wastewater.interlis.utils.various import InterlisImporterExporterError
from teksi_wastewater.utils.database_utils import DatabaseUtils


class TestPartialExportCandidate(TestInterlis):
    def test_native_strict_scope(self):
        io = InterlisImporterExporter()
        io.interlis_import(xtf_file_input=self._get_data_filename(TEST_DATASET_ORGANISATIONS))
        io = InterlisImporterExporter()
        io.interlis_import(xtf_file_input=self._get_data_filename(TEST_DATASET_DSS))
        ca = "ch080qwzEZ001008"
        seed = "ch080qwzAK000001"
        card = "ch080qwzSK000002"
        selection = [seed, "ch080qwzAK000037", "ch080qwzAK000043",
                     "ch080qwzAK001117", "ch080qwzAK001206"]
        with DatabaseUtils.PsycopgConnection() as db:
            with db.cursor() as cur:
                cur.execute(
                    "UPDATE tww_od.catchment_area SET fk_wastewater_networkelement_rw_planned=%s, "
                    + ", ".join(f"{name}=%s" for name, _ in FIELDS)
                    + " WHERE obj_id=%s", (seed, *([card] * 4), ca)
                )
                assert cur.rowcount == 1
            db.commit()

        def output_paths(label):
            request = Path(self._get_output_filename(f"issue745-candidate-{label}.xtf"))
            return request, request.with_name(f"{request.stem}_{config.MODEL_NAME_DSS}.xtf")

        def export(label, ids=None):
            request, output = output_paths(label)
            start = perf_counter()
            mapper = InterlisExporterToIntermediateSchema
            with patch.object(
                mapper, "_diagnose_export_dependencies", autospec=True,
                side_effect=mapper._diagnose_export_dependencies,
            ) as diagnose:
                try:
                    io.interlis_export(
                        xtf_file_output=str(request), export_models=[config.MODEL_NAME_DSS],
                        selected_ids=ids, limit_to_selection=ids is not None, user_interaction=False
                    )
                except InterlisImporterExporterError:
                    diagnose.assert_called_once()
                    print("ISSUE745_FAST_PATH_FALLBACK", label, flush=True)
                    raise
                else:
                    diagnose.assert_not_called()
                    print("ISSUE745_FAST_PATH_NO_DIAGNOSTIC", label, flush=True)
            assert output.is_file(), output
            print("ISSUE745_CANDIDATE_EXPORT", label, perf_counter() - start, flush=True)
            return output

        def check_refs(output):
            refs = {local(e.tag): e.attrib.get("REF") for e in objects(output, "einzugsgebiet")[ca]}
            assert all(refs.get(role) == card for _, role in FIELDS), refs
            assert card in objects(output, "stammkarte")

        def association_count():
            return DatabaseUtils.fetchone(
                "SELECT count(*) FROM tww_app_pg2ili.messstelle_referenzstelleassoc"
            )[0]

        def rejected(label, ids):
            request, output = output_paths(label)
            with pytest.raises(InterlisImporterExporterError) as caught:
                export(label, ids)
            assert not output.exists(), output
            error = caught.value
            assert "missing export dependencies" in error.additional_text, error.additional_text
            assert error.log_path and Path(error.log_path).is_file()
            print("ISSUE745_CANDIDATE_REJECTION", label, error.additional_text, flush=True)
            # Failure must roll back the intermediate mapped objects.
            assert DatabaseUtils.fetchone("SELECT count(*) FROM tww_app_pg2ili.einzugsgebiet")[0] == 0
            return error.additional_text

        full = export("full")
        check_refs(full)
        assert association_count() == 1
        print("ISSUE745_CANDIDATE_FULL_OK", flush=True)

        message = rejected("seed", [seed])
        for _, role in FIELDS:
            assert f"einzugsgebiet.{role}" in message
        assert card in message
        assert "ueberlauf.ueberlaufnachref" in message
        assert "messstelle_referenzstelleassoc" not in message

        partial = export("confirmed-scope", selection)
        check_refs(partial)
        assert association_count() == 0
        assert set(objects(partial, "abwasserknoten")) == set(selection)
        print("ISSUE745_CANDIDATE_PARTIAL_OK", flush=True)

        # Validate the actual produced XTF through the existing native validator.
        # Keep the two reports distinct from the intermediate-FK result.
        io._import_validate_xtf_file(str(full))
        io._import_validate_xtf_file(str(partial))
        print("ISSUE745_CANDIDATE_XTF_VALID", flush=True)

        # Verify that an association with one selected endpoint is not silently
        # dropped, and that a fully selected association survives.
        stations = ["ch080qwzMS001262", "ch080qwzMS001263"]
        with DatabaseUtils.PsycopgConnection() as db:
            with db.cursor() as cur:
                cur.execute("SELECT fk_wastewater_structure FROM tww_od.wastewater_networkelement WHERE obj_id=%s", (seed,))
                structure = cur.fetchone()[0]
                assert structure
                cur.execute("UPDATE tww_od.measuring_point SET fk_wastewater_structure=%s WHERE obj_id=%s", (structure, stations[0]))
                assert cur.rowcount == 1
            db.commit()
        message = rejected("one-sided-association", selection)
        assert "messstelle_referenzstelleassoc." in message
        assert stations[1] in message
        with DatabaseUtils.PsycopgConnection() as db:
            with db.cursor() as cur:
                cur.execute("UPDATE tww_od.measuring_point SET fk_wastewater_structure=%s WHERE obj_id=%s", (structure, stations[1]))
                assert cur.rowcount == 1
            db.commit()
        both = export("both-stations", selection)
        assert association_count() == 1
        assert set(stations) <= set(objects(both, "messstelle"))
        print("ISSUE745_CANDIDATE_ASSOCIATIONS_OK", flush=True)
        print("ISSUE745_CANDIDATE_VERIFIED", flush=True)

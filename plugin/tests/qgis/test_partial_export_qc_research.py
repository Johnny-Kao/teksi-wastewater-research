"""Compare the historical valid partial export and measure validation overhead."""
import hashlib
import json
import statistics
import xml.etree.ElementTree as ET
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from .test_interlis import TestInterlis
from .test_issue745_research import objects
from teksi_wastewater.interlis import config
from teksi_wastewater.interlis.interlis_importer_exporter import InterlisImporterExporter
from teksi_wastewater.interlis.interlis_model_mapping.interlis_exporter_to_intermediate_schema import (
    InterlisExporterToIntermediateSchema,
)


def canonical_object(element):
    return (
        element.tag,
        sorted(element.attrib.items()),
        (element.text or "").strip(),
        [canonical_object(child) for child in element],
    )


class TestPartialExportQC(TestInterlis):
    def test_existing_valid_selection_and_cost(self):
        io = InterlisImporterExporter()
        for name in (
            "minimal-dataset-organisation-arbon-only.xtf",
            "minimal-dataset-SIA405-ABWASSER.xtf",
            "minimal-dataset-DSS.xtf",
            "minimal-dataset-VSA-KEK-manhole-damage.xtf",
            "minimal-dataset-SIA405-ABWASSER-modified.xtf",
        ):
            io.interlis_import(xtf_file_input=self._get_data_filename(name))
        selection = ["ch000000WN000002", "ch000000WN000003", "ch000000RE000002"]
        mapper = InterlisExporterToIntermediateSchema
        original = mapper._export
        original_check = getattr(mapper, "_check_export_dependencies", None)
        diagnose = getattr(mapper, "_diagnose_export_dependencies", None)
        report = {"mode": "fast-path" if diagnose else "baseline", "cases": {}}
        timing = {}

        def timed_export(exporter):
            start = perf_counter()
            original(exporter)
            timing["mapping_seconds"] = perf_counter() - start

        def timed_check(exporter):
            # Compare the actual new production method (including savepoint)
            # against the previous diagnostic scan in the same transaction.
            connection = exporter.abwasser_session.connection()
            scan, fast = [], []
            for _ in range(5):
                start = perf_counter()
                diagnose(exporter)
                scan.append(perf_counter() - start)
                nested = connection.begin_nested()
                try:
                    with patch.object(mapper, "_diagnose_export_dependencies", side_effect=AssertionError("Unexpected diagnostic on valid selection")):
                        start = perf_counter()
                        original_check(exporter)
                        fast.append(perf_counter() - start)
                finally:
                    nested.rollback()
            timing["validation_samples_seconds"] = scan
            timing["fast_path_samples_seconds"] = fast
            timing["validation_median_seconds"] = statistics.median(scan)
            timing["fast_path_median_seconds"] = statistics.median(fast)
            # Finish through the actual production path without an outer
            # benchmark savepoint.
            with patch.object(mapper, "_diagnose_export_dependencies", side_effect=AssertionError("Unexpected diagnostic on valid selection")):
                original_check(exporter)

        for label, ids in (("full", None), ("historical-selection", selection)):
            timing = {}
            request = Path(self._get_output_filename(f"issue745-qc-{label}.xtf"))
            output = request.with_name(f"{request.stem}_{config.MODEL_NAME_DSS}.xtf")
            kwargs = dict(xtf_file_output=str(request), export_models=[config.MODEL_NAME_DSS],
                          selected_ids=ids, user_interaction=False)
            start = perf_counter()
            with patch.object(mapper, "_export", timed_export):
                if original_check:
                    with patch.object(mapper, "_check_export_dependencies", timed_check):
                        io.interlis_export(**kwargs)
                else:
                    io.interlis_export(**kwargs)
            timing["total_seconds_including_samples"] = perf_counter() - start
            assert output.is_file()
            if ids:
                profiles = objects(output, "rohrprofil")
                assert "ch000000PP000001" not in profiles
                assert "ch000000PP000002" in profiles
            io._import_validate_xtf_file(str(output))
            root = ET.parse(output).getroot()
            records = [canonical_object(e) for e in root.iter() if "TID" in e.attrib]
            serialized = sorted(json.dumps(r, ensure_ascii=False) for r in records)
            timing["object_count"] = len(records)
            timing["object_sha256"] = hashlib.sha256(json.dumps(serialized).encode()).hexdigest()
            report["cases"][label] = timing
            print("ISSUE745_QC_CASE", label, json.dumps(timing), flush=True)
        Path(self._get_output_filename("issue745-qc-report.json")).write_text(json.dumps(report, indent=2))
        print("ISSUE745_QC_EXISTING_SELECTION_VERIFIED", flush=True)

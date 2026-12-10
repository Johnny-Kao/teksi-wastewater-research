"""Compare DSS exchange and GEP aggregation in the real upstream DSS fixture."""
import os
from pathlib import Path

from . import test_interlis as fixture
from .test_gep01 import cards, relation_map
from teksi_wastewater.interlis import config
from teksi_wastewater.interlis.interlis_importer_exporter import (
    InterlisImporterExporter, InterlisImporterExporterError,
)
from teksi_wastewater.utils.database_utils import DatabaseUtils

MODE = os.environ["GEP02_INTEGRATION_MODE"]
MAPPING = os.environ["GEP02_MAPPING"] == "true"
VIEW = "tww_app.vw_catchment_area_totals_aggregated"


class TestGep02Separation(fixture.TestInterlis):
    def test_dss_exchange_and_aggregation_are_independent(self):
        source = self._get_data_filename(fixture.TEST_DATASET_DSS)
        expected = relation_map(cards(source), "Naechstes_SBWRef")
        self.assertTrue(any(k == v for k, v in expected.items()))
        io = InterlisImporterExporter()
        io.interlis_import(xtf_file_input=self._get_data_filename(fixture.TEST_DATASET_ORGANISATIONS))
        io = InterlisImporterExporter()
        io.interlis_import(xtf_file_input=source)

        def links():
            return dict(DatabaseUtils.fetchall("SELECT obj_id::text, fk_next_special_building::text FROM tww_od.log_card"))

        actual = links()
        self.assertTrue(set(expected) <= set(actual))
        if MAPPING:
            self.assertEqual({k: actual[k] for k in expected}, expected)
        else:
            # Upstream main still omits these references during DSS import (#1283).
            # Seed the exact fixture links in the isolated DB to represent existing
            # databases independently of that mapper change.
            with DatabaseUtils.PsycopgConnection() as conn:
                cur = conn.cursor()
                for k, v in expected.items():
                    cur.execute("UPDATE tww_od.log_card SET fk_next_special_building=%s WHERE obj_id=%s", (v, k))
        before = links()
        self.assertTrue(any(k == v for k, v in before.items()))
        print("DSS IMPORT COMPLETE; cycle preserved/seeded; mode=", MODE, "mapping=", MAPPING, flush=True)

        for sql in [f"REFRESH MATERIALIZED VIEW {VIEW}",
                    f"REFRESH MATERIALIZED VIEW CONCURRENTLY {VIEW}"]:
            if MODE == "baseline":
                DatabaseUtils.execute(sql)
            else:
                with self.assertRaisesRegex(Exception, "Log card downstream chains do not terminate"):
                    DatabaseUtils.execute(sql)
        self.assertEqual(links(), before)

        def export(label):
            path = Path(self._get_output_filename(f"gep02-{label}.xtf"))
            io.interlis_export(xtf_file_output=str(path), export_models=[config.MODEL_NAME_DSS],
                               logs_next_to_file=True, user_interaction=False)
            out = path.with_name(f"{path.stem}_{config.MODEL_NAME_DSS}{path.suffix}")
            self.assertTrue(out.is_file())
            if MAPPING:
                exported = relation_map(cards(out), "Naechstes_SBWRef")
                self.assertTrue(set(expected) <= set(exported))
                self.assertEqual({k: exported[k] for k in expected}, {k: links()[k] for k in expected})
            return out

        if MODE == "c2":
            with self.assertRaises(InterlisImporterExporterError) as exc:
                export("cyclic")
            # The actual checker result, not an unrelated model fetch or export failure.
            self.assertTrue("log_card_topology" in str(vars(exc.exception)) or
                            "log_card_topology" in str(exc.exception), repr(vars(exc.exception)))
            print("C2 CYCLIC DSS EXPORT BLOCKED BY GEP CHECK", flush=True)
        else:
            print("CYCLIC DSS EXPORT SUCCEEDED", export("cyclic"), flush=True)
        self.assertEqual(links(), before)

        # Repair only self-references in this fixture, not production data.
        DatabaseUtils.execute("UPDATE tww_od.log_card SET fk_next_special_building=NULL WHERE fk_next_special_building=obj_id")
        repaired = {k: None if k == v else v for k, v in before.items()}
        self.assertEqual(links(), repaired)
        DatabaseUtils.execute(f"REFRESH MATERIALIZED VIEW {VIEW}")
        export("repaired")
        self.assertEqual(links(), repaired)
        print("REPAIR, REFRESH, EXPORT SUCCEEDED", flush=True)

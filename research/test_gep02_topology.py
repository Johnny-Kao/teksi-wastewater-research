"""Native PostgreSQL regression using the existing upstream fixture helpers."""
import os
from unittest.mock import patch

import psycopg

from . import test_catchment_area_totals as upstream


class TestLogCardTopology(upstream.TestCatchmentAreaTotals):
    def setUp(self):
        self.conn.rollback()

    def tearDown(self):
        self.conn.rollback()

    def fixture(self):
        a, node = self.make_log_card("Terminal", 2601000)
        b, bnode = self.make_log_card("Upstream", 2601100)
        c, cnode = self.make_log_card("Independent", 2601200)
        d, dnode = self.make_log_card("Tributary", 2601300)
        totals = {card: self.make_totals(n) for card, n in [(a,node),(b,bnode),(c,cnode),(d,dnode)]}
        for card, pop in [(a, 10), (b, 20), (c, 30), (d, 40)]:
            self.insert("catchment_area", {
                "surface_area": 1,
                "fk_special_building_ww_current": card,
                "population_density_current": pop,
                "waste_water_production_current": pop,
            }, schema="tww_od")
        self.link(b, a)
        self.link(d, b)
        self.assert_totals(totals[a], {"population": 70, "waste_water_production": 70})
        self.assert_totals(totals[c], {"population": 30})
        return a, b, c, d, totals

    def link(self, source, target):
        self.update("log_card", {"fk_next_special_building": target}, source, schema="tww_od")

    def raw_refresh(self):
        self.cursor().execute("REFRESH MATERIALIZED VIEW tww_app.vw_catchment_area_totals_aggregated")

    def population(self, totals):
        return self.select("vw_catchment_area_totals_aggregated", totals)["population"]

    def run_case(self, multi):
        a, b, c, d, totals = self.fixture()
        self.link(a, b if multi else a)
        expected = {a, b, d}
        if os.environ["GEP02_MODE"] == "baseline":
            self.raw_refresh()
            actual = {card: self.population(totals[card]) for card in totals}
            print("BASELINE_SILENT_OMISSION", actual, flush=True)
            self.assertTrue(all(actual[card] is None for card in expected), actual)
            self.assertEqual(actual[c], 30)
        else:
            from teksi_wastewater.interlis import config
            from teksi_wastewater.utils.database_utils import DatabaseUtils, TWWIntegrityChecker
            self.assertEqual(set(row[0] for row in self.cursor().execute(
                "SELECT obj_id FROM tww_app.log_card_unrooted_ids()"
            ).fetchall()), expected)
            # Exercise the production checker with the same real transaction.
            def fetchall(query):
                return self.cursor().execute(query).fetchall()
            checker = TWWIntegrityChecker(models=[config.MODEL_NAME_DSS])
            with patch.object(DatabaseUtils, "fetchall", side_effect=fetchall):
                failed, msg, count = checker._check_log_card_topology()
                self.assertTrue(failed)
                self.assertEqual(count, 3)
                for card in expected:
                    self.assertIn(card, msg)
                self.assertNotIn(c, msg)
            queries = [
                "SELECT tww_app.update_catchment_area_totals(NULL, true)",
                "SELECT tww_app.refresh_materialized_views('tww_app','vw_catchment_area_totals_aggregated')",
            ]
            if os.environ["GEP02_MODE"] in ("view", "reuse", "reuse_compat"):
                queries.extend([
                    "REFRESH MATERIALIZED VIEW tww_app.vw_catchment_area_totals_aggregated",
                    "REFRESH MATERIALIZED VIEW CONCURRENTLY tww_app.vw_catchment_area_totals_aggregated",
                ])
            for query in queries:
                with self.assertRaisesRegex(psycopg.Error, "Log card downstream chains do not terminate"):
                    with self.conn.transaction():
                        self.cursor().execute(query)
                self.assertEqual(self.population(totals[a]), 70)
                self.assertEqual(self.population(totals[c]), 30)
                print("BLOCKED", query, flush=True)
            # Repair is explicit, not performed by the checker.
            self.link(a, None)
            with patch.object(DatabaseUtils, "fetchall", side_effect=fetchall):
                self.assertEqual(checker._check_log_card_topology(), (False, "", 0))
            self.cursor().execute("SELECT tww_app.refresh_materialized_views('tww_app','vw_catchment_area_totals_aggregated')")
            self.assertEqual(self.population(totals[a]), 70)
            self.assertEqual(self.population(totals[c]), 30)
            print("CANDIDATE_DETECTED_AND_PRESERVED", expected, flush=True)

    def test_self_loop(self):
        self.run_case(False)

    def test_multi_node_cycle(self):
        self.run_case(True)

"""Native performance, rebuild and concurrent transaction observations."""
import json
import os
import statistics
import time
from pathlib import Path

import psycopg

from . import test_gep02_topology as fixtures

VIEW = "tww_app.vw_catchment_area_totals_aggregated"
REFRESH = f"REFRESH MATERIALIZED VIEW {VIEW}"
MODE = os.environ["GEP02_MODE"]


class TestHardening(fixtures.TestLogCardTopology):
    # Reuse fixture methods without rerunning inherited tests in this module.
    test_self_loop = None
    test_multi_node_cycle = None
    test_direct_catchment_without_main_structure = None
    test_direct_areas_are_not_multiplied_by_upstream_cards = None

    def test_benchmark(self):
        a, b, c, d, totals = self.fixture()
        for n in (1000, 10000, 50000):
            with self.conn.transaction(force_rollback=True):
                self.cursor().execute("""
                    INSERT INTO tww_od.log_card(obj_id, fk_next_special_building)
                    SELECT 'ch000000LC' || lpad((100000+i)::text,6,'0'),
                           CASE WHEN mod(i, 10) = 1 THEN %s
                                ELSE 'ch000000LC' || lpad((100000+i-1)::text,6,'0')
                           END
                    FROM generate_series(1,%s) AS s(i)
                """, (a, n))
                self.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
                self.cursor().execute("ANALYZE tww_od.log_card")
                samples = []
                for _ in range(6):
                    start = time.perf_counter()
                    self.cursor().execute(REFRESH)
                    samples.append((time.perf_counter() - start)*1000)
                self.assertEqual(self.population(totals[a]), 70)
                print("BENCHMARK", json.dumps({
                    "mode": MODE, "additional_cards": n,
                    "samples_ms": [round(x,2) for x in samples[1:]],
                    "median_ms": round(statistics.median(samples[1:]),2),
                }), flush=True)

    def test_recreate_existing_view(self):
        if MODE not in ("view", "reuse", "reuse_compat"):
            self.skipTest("view-level candidates only")
        a, b, c, d, totals = self.fixture()
        definition = Path("/pum/datamodel/app/view/gep_views/vw_catchment_area_totals_aggregated.sql").read_text()
        # Same CREATE ... WITH DATA as upstream PUM app rebuild, within a savepoint.
        def recreate():
            self.cursor().execute(f"DROP MATERIALIZED VIEW {VIEW} CASCADE")
            self.cursor().execute(definition)
        with self.conn.transaction(force_rollback=True):
            recreate()
            self.assertEqual(self.population(totals[a]), 70)
        self.link(a, a)
        if MODE == "reuse_compat":
            with self.conn.transaction(force_rollback=True):
                recreate()
                populated = self.cursor().execute(
                    "SELECT ispopulated FROM pg_matviews WHERE schemaname='tww_app' AND matviewname='vw_catchment_area_totals_aggregated'"
                ).fetchone()[0]
                self.assertFalse(populated)
                with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState):
                    with self.conn.transaction():
                        self.population(totals[a])
                self.assertEqual(self.select("log_card", a, schema="tww_od")["fk_next_special_building"], a)
                with self.assertRaisesRegex(psycopg.Error, "Log card downstream chains do not terminate"):
                    with self.conn.transaction():
                        self.cursor().execute("SELECT tww_app.refresh_materialized_views('tww_app','vw_catchment_area_totals_aggregated')")
                self.link(a, None)
                self.cursor().execute("SELECT tww_app.refresh_materialized_views('tww_app','vw_catchment_area_totals_aggregated')")
                self.assertEqual(self.population(totals[a]), 70)
                self.assertEqual(self.population(totals[c]), 30)
                print("LEGACY_REBUILD preserved_input=yes unpopulated=yes recovery=yes", flush=True)
            self.assertEqual(self.population(totals[a]), 70)
            return
        try:
            with self.conn.transaction(force_rollback=True):
                recreate()
        except psycopg.Error as exc:
            self.assertIn("Log card downstream chains do not terminate", str(exc))
            print("REBUILD_EXISTING_CYCLE BLOCKED", str(exc).splitlines()[0], flush=True)
        else:
            print("REBUILD_EXISTING_CYCLE ALLOWED", flush=True)
        self.assertEqual(self.population(totals[a]), 70)
        self.assertEqual(self.select("log_card", a, schema="tww_od")["fk_next_special_building"], a)

    def test_empty_aggregation(self):
        if MODE not in ("view", "reuse", "reuse_compat"):
            self.skipTest("view-level candidates only")
        a, _ = self.make_log_card("No totals", 2603000)
        self.link(a, a)
        self.assertEqual(self.cursor().execute("SELECT count(*) FROM tww_od.catchment_area_totals").fetchone()[0], 0)
        try:
            with self.conn.transaction():
                self.cursor().execute(REFRESH)
        except psycopg.Error as exc:
            self.assertIn("Log card downstream chains do not terminate", str(exc))
            print("EMPTY_AGGREGATION BLOCKED", flush=True)
        else:
            self.fail("Invalid topology not rejected when no totals exist")

    def test_z_overlapping_transactions(self):
        if MODE not in ("view", "reuse", "reuse_compat"):
            self.skipTest("view-level candidates only")
        a, b, c, d, totals = self.fixture()
        self.conn.commit()
        dsn = f"service={os.environ.get('PGSERVICE','pg_tww')}"
        try:
            with psycopg.connect(dsn) as writer:
                # Reader takes a valid snapshot before writer commits a cycle.
                self.cursor().execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
                self.cursor().execute("SELECT count(*) FROM tww_od.log_card").fetchone()
                writer.execute("UPDATE tww_od.log_card SET fk_next_special_building=obj_id WHERE obj_id=%s", (a,))
                writer.commit()
                self.cursor().execute(REFRESH)
                self.assertEqual(self.population(totals[a]), 70)
                self.conn.rollback()
                # A fresh transaction sees the committed cycle and cannot refresh.
                with self.assertRaisesRegex(psycopg.Error, "Log card downstream chains do not terminate"):
                    with self.conn.transaction():
                        self.cursor().execute(REFRESH)
                self.assertEqual(self.population(totals[a]), 70)
                self.conn.rollback()
                writer.execute("UPDATE tww_od.log_card SET fk_next_special_building=NULL WHERE obj_id=%s", (a,))
                writer.commit()
                self.cursor().execute(REFRESH)
                self.assertEqual(self.population(totals[a]), 70)
                print("OVERLAPPING_TRANSACTIONS snapshot_consistent=yes new_snapshot_rejects=yes recovery=yes", flush=True)
        finally:
            self.conn.rollback()

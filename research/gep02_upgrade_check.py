"""Check real PUM upgrade state on an isolated database with legacy data."""
import os
import sys

import psycopg

mode = sys.argv[1]
assert mode in ("seed-valid", "seed-cycle", "verify-valid", "verify-cycle")
cycle = mode.endswith("cycle")
a, b, c = ("ch080qwzSK000001", "ch080qwzSK000002", "ch080qwzSK000003")
view = "tww_app.vw_catchment_area_totals_aggregated"

with psycopg.connect(f"service={os.environ.get('PGSERVICE', 'pg_tww')}") as conn:
    def populated():
        return conn.execute(
            "SELECT ispopulated FROM pg_matviews WHERE schemaname='tww_app' AND matviewname='vw_catchment_area_totals_aggregated'"
        ).fetchone()[0]

    if mode.startswith("seed"):
        conn.execute("INSERT INTO tww_od.log_card(obj_id) VALUES (%s), (%s), (%s)", (a, b, c))
        conn.execute("UPDATE tww_od.log_card SET fk_next_special_building=%s WHERE obj_id=%s", (a, b))
        if cycle:
            conn.execute("UPDATE tww_od.log_card SET fk_next_special_building=%s WHERE obj_id=%s", (a, a))
        assert populated(), "Legacy application view must exist and be populated"
        conn.execute(f"REFRESH MATERIALIZED VIEW {view}")
        print("LEGACY_SEEDED", mode, flush=True)
    else:
        rows = dict(conn.execute("SELECT obj_id::text, fk_next_special_building::text FROM tww_od.log_card").fetchall())
        assert rows == {a: a if cycle else None, b: a, c: None}, rows
        assert populated() == (not cycle)
        if cycle:
            assert {r[0] for r in conn.execute("SELECT obj_id FROM tww_app.log_card_unrooted_ids()")} == {a,b}
            try:
                with conn.transaction():
                    conn.execute(f"SELECT * FROM {view}")
            except psycopg.errors.ObjectNotInPrerequisiteState:
                pass
            else:
                raise AssertionError("Unpopulated aggregate was readable")
            try:
                with conn.transaction():
                    conn.execute("SELECT tww_app.refresh_materialized_views('tww_app','vw_catchment_area_totals_aggregated')")
            except psycopg.Error as exc:
                assert "Log card downstream chains do not terminate" in str(exc), exc
            else:
                raise AssertionError("Invalid topology refresh was accepted")
            conn.execute("UPDATE tww_od.log_card SET fk_next_special_building=NULL WHERE obj_id=%s", (a,))
        conn.execute("SELECT tww_app.refresh_materialized_views('tww_app','vw_catchment_area_totals_aggregated')")
        assert populated()
        assert conn.execute("SELECT count(*) FROM tww_app.log_card_unrooted_ids()").fetchone()[0] == 0
        print("PUM_UPGRADE", mode, "source_preserved=yes recovery=yes", flush=True)

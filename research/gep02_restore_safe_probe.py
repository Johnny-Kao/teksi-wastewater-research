"""Exercise restore-safe GEP aggregation using upstream's native DB fixtures."""
import os
import sys

import psycopg
from datamodel.test.test_catchment_area_totals import TestCatchmentAreaTotals

mode = sys.argv[1]
view = "tww_app.vw_catchment_area_totals_aggregated"
ids = tuple(f"ch080qwzSK00000{i}" for i in range(1, 5))
a, b, c, d = ids
service = os.environ.get("PGSERVICE", "pg_tww")
dsn = f"service={service}" + (f" dbname={sys.argv[2]}" if len(sys.argv) > 2 else "")


def links(cur):
    cur.execute("SELECT obj_id::text, fk_next_special_building::text FROM tww_od.log_card ORDER BY obj_id")
    return dict(cur.fetchall())


def cycle(cur, multi=False):
    cur.execute("UPDATE tww_od.log_card SET fk_next_special_building=%s WHERE obj_id=%s", (b if multi else a, a))


def rows(conn):
    with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        cur.execute(f"""
            SELECT lc.obj_id AS card_id, aggr.*
            FROM {view} aggr
            JOIN tww_od.catchment_area_totals cat ON cat.obj_id=aggr.obj_id
            JOIN tww_od.hydraulic_char_data hcd ON hcd.obj_id=cat.fk_hydraulic_char_data
            JOIN tww_od.log_card lc ON lc.fk_pwwf_wastewater_node=hcd.fk_wastewater_node
            WHERE lc.obj_id::text = ANY(%s)
        """, (list(ids),))
        results = cur.fetchall()
        assert len(results) == 4, results
        return {r["card_id"]: r for r in results}


def check(conn, invalid):
    result = rows(conn)
    for card, population in ((a, 70), (b, 60), (c, 30), (d, 40)):
        row = result[card]
        expected_valid = card == c or not invalid
        assert row["topology_valid"] is expected_valid, row
        if expected_valid:
            assert row["population"] == population, row
            assert row["waste_water_production"] == population, row
        else:
            assert all(v is None for k, v in row.items() if k not in ("card_id", "obj_id", "topology_valid")), row
    print("AGGREGATION", "invalid affected only" if invalid else "valid 70/60/30/40", flush=True)


with psycopg.connect(dsn) as conn:
    cur = conn.cursor()
    if mode.startswith("seed"):
        TestCatchmentAreaTotals.conn = conn
        fixture = TestCatchmentAreaTotals()
        for card, pop, x in zip(ids, (10, 20, 30, 40), (2601000, 2601100, 2601200, 2601300)):
            returned, node = fixture.make_log_card("GEP C4 " + card, x, obj_id=card)
            assert returned == card
            fixture.make_totals(node)
            fixture.insert("catchment_area", {
                "surface_area": 1, "fk_special_building_ww_current": card,
                "population_density_current": pop, "waste_water_production_current": pop,
            }, schema="tww_od")
        cur.execute("UPDATE tww_od.log_card SET fk_next_special_building=%s WHERE obj_id=%s", (a, b))
        cur.execute("UPDATE tww_od.log_card SET fk_next_special_building=%s WHERE obj_id=%s", (b, d))
        if mode == "seed-cycle":
            cycle(cur)
        cur.execute(f"REFRESH MATERIALIZED VIEW {view}")
    elif mode == "stale":
        check(conn, False)
        cycle(cur)
        check(conn, False)  # intentionally stale until PostgreSQL recomputes on restore
    elif mode == "verify-valid":
        check(conn, False)
    elif mode == "verify-cycle":
        check(conn, True)
        assert links(cur)[a] in (a, b)
    elif mode == "exercise":
        before = links(cur)
        cur.execute(f"REFRESH MATERIALIZED VIEW {view}")
        check(conn, True)
        cur.execute(f"REFRESH MATERIALIZED VIEW CONCURRENTLY {view}")
        check(conn, True)
        cur.execute("SELECT tww_app.refresh_materialized_views('tww_app',NULL,true)")
        check(conn, True)
        assert links(cur) == before
        cur.execute("SELECT to_jsonb(cat) FROM tww_od.catchment_area_totals cat ORDER BY obj_id")
        raw = cur.fetchall()
        try:
            with conn.transaction():
                cur.execute("SELECT tww_app.update_catchment_area_totals(NULL,true)")
        except psycopg.Error as exc:
            assert "Cannot update stored catchment totals: invalid log card topology" in str(exc), exc
        else:
            raise AssertionError("Stored totals writer unexpectedly accepted invalid results")
        cur.execute("SELECT to_jsonb(cat) FROM tww_od.catchment_area_totals cat ORDER BY obj_id")
        assert cur.fetchall() == raw
        cycle(cur, multi=True)
        cur.execute(f"REFRESH MATERIALIZED VIEW {view}")
        check(conn, True)
        cur.execute("UPDATE tww_od.log_card SET fk_next_special_building=NULL WHERE obj_id=%s", (a,))
        cur.execute(f"REFRESH MATERIALIZED VIEW {view}")
        check(conn, False)
        assert links(cur) == {**before, a: None}
        print("C4 REFRESH / WRITER SAFETY / TWO-NODE CYCLE / RECOVERY PASS", flush=True)
    else:
        raise ValueError(mode)

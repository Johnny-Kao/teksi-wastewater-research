"""Final staging QC: same database, actual submitted view vs baseline view definition."""
import json
import os
import statistics
import time
from pathlib import Path

import psycopg
from datamodel.test.test_catchment_area_totals import TestCatchmentAreaTotals

VIEW = "tww_app.vw_catchment_area_totals_aggregated"
BASE = VIEW + "_baseline"
A = "ch080qwzSK000001"
C = "ch080qwzSK000003"
dsn = f"service={os.environ.get('PGSERVICE', 'pg_tww')}"

def population(conn, view, card):
    return conn.execute(f"""
        SELECT aggr.population
        FROM {view} aggr
        JOIN tww_od.catchment_area_totals cat ON cat.obj_id=aggr.obj_id
        JOIN tww_od.hydraulic_char_data hcd ON hcd.obj_id=cat.fk_hydraulic_char_data
        JOIN tww_od.log_card lc ON lc.fk_pwwf_wastewater_node=hcd.fk_wastewater_node
        WHERE lc.obj_id=%s
    """, (card,)).fetchone()[0]

def topology(conn, card):
    return conn.execute(f"""
        SELECT aggr.topology_valid
        FROM {VIEW} aggr
        JOIN tww_od.catchment_area_totals cat ON cat.obj_id=aggr.obj_id
        JOIN tww_od.hydraulic_char_data hcd ON hcd.obj_id=cat.fk_hydraulic_char_data
        JOIN tww_od.log_card lc ON lc.fk_pwwf_wastewater_node=hcd.fk_wastewater_node
        WHERE lc.obj_id=%s
    """, (card,)).fetchone()[0]

with psycopg.connect(dsn) as conn:
    # Benchmark is confined to a disposable CI database seeded by the native fixture.
    # Only the baseline relation/index name is changed, not its defining query.
    baseline = Path("/pum/.gep02-baseline.sql").read_text()
    assert baseline.count("vw_catchment_area_totals_aggregated") == 3
    conn.execute(baseline.replace("vw_catchment_area_totals_aggregated", "vw_catchment_area_totals_aggregated_baseline"))
    for n in (0, 1000, 10000, 50000):
        with conn.transaction(force_rollback=True):
            if n:
                conn.execute("""
                    INSERT INTO tww_od.log_card(obj_id, fk_next_special_building)
                    SELECT 'ch000000LC' || lpad((100000+i)::text,6,'0'),
                           CASE WHEN mod(i,10)=1 THEN %s
                                ELSE 'ch000000LC' || lpad((100000+i-1)::text,6,'0') END
                    FROM generate_series(1,%s) s(i)
                """, (A,n))
                conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
                conn.execute("ANALYZE tww_od.log_card")
            times = {"base": [], "c4": []}
            for i in range(7):
                # Alternate order to reduce cache/run-order bias, discard first pair.
                pairs = (("base", BASE), ("c4", VIEW))
                if i % 2:
                    pairs = pairs[::-1]
                for key, relation in pairs:
                    start = time.perf_counter()
                    conn.execute(f"REFRESH MATERIALIZED VIEW {relation}")
                    elapsed = (time.perf_counter() - start) * 1000
                    if i:
                        times[key].append(round(elapsed, 3))
            assert population(conn, VIEW, A) == population(conn, BASE, A) == 70
            assert population(conn, VIEW, C) == population(conn, BASE, C) == 30
            assert not conn.execute(f"""
                SELECT EXISTS (
                    (SELECT to_jsonb(v)-'topology_valid' FROM {VIEW} v EXCEPT ALL SELECT to_jsonb(b) FROM {BASE} b)
                    UNION ALL
                    (SELECT to_jsonb(b) FROM {BASE} b EXCEPT ALL SELECT to_jsonb(v)-'topology_valid' FROM {VIEW} v)
                )
            """).fetchone()[0]
            med = {key: round(statistics.median(v),3) for key,v in times.items()}
            print("EXACT_C4_BENCHMARK", json.dumps({"additional_cards":n, "samples_ms":times,"median_ms":med,"delta_ms":round(med["c4"]-med["base"],3),"delta_pct":round(100*(med["c4"]/med["base"]-1),2)}),flush=True)

# Snapshot consistency: a refresh sees one committed snapshot, not a mixture.
with psycopg.connect(dsn) as reader, psycopg.connect(dsn) as writer:
    reader.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
    reader.execute("SELECT count(*) FROM tww_od.log_card").fetchone()
    writer.execute("UPDATE tww_od.log_card SET fk_next_special_building=obj_id WHERE obj_id=%s",(A,))
    writer.commit()
    reader.execute(f"REFRESH MATERIALIZED VIEW {VIEW}")
    assert population(reader, VIEW, A) == 70 and topology(reader,A)
    reader.rollback()
    reader.execute(f"REFRESH MATERIALIZED VIEW {VIEW}")
    assert population(reader, VIEW, A) is None and not topology(reader,A)
    assert population(reader, VIEW, C) == 30 and topology(reader,C)
    reader.commit()
    writer.execute("UPDATE tww_od.log_card SET fk_next_special_building=NULL WHERE obj_id=%s",(A,))
    writer.commit()
    reader.execute(f"REFRESH MATERIALIZED VIEW {VIEW}")
    assert population(reader, VIEW, A) == 70 and topology(reader,A)
    print("EXACT_C4_SNAPSHOT_CONSISTENCY_PASS", flush=True)

"""Research ordinary reach deletion/reconnection and persisted node classifications.

Use the actual upstream PUM schema and its public editable views. Compare
incremental results against the upstream full recomputation, not mocked SQL.
"""
import json
import os
import sys
from pathlib import Path

import psycopg

UPSTREAM = Path(__file__).resolve().parents[1] / "upstream"
sys.path.insert(0, str(UPSTREAM))
from datamodel.test.test_network import TestNetwork


def main():
    t = TestNetwork()
    with psycopg.connect(os.environ["TEKSI_DB_DSN"]) as conn:
        t.__class__.conn = conn
        try:
            def node(name, x, y):
                return t.make_manhole(name, x, y)[1]

            def reach(name, a, b, from_node, to_node):
                oid, _, _ = t.make_reach(name, *a, *b)
                t.connect_reach(oid, from_id=from_node, to_id=to_node)
                with conn.cursor() as cur:
                    cur.execute("SELECT code FROM tww_vl.channel_usage_current WHERE tww_symbology_order IS NOT NULL ORDER BY tww_symbology_order,code LIMIT 1")
                    usage = cur.fetchone()[0]
                    cur.execute("SELECT code FROM tww_vl.channel_function_hierarchic WHERE tww_symbology_order IS NOT NULL ORDER BY tww_symbology_order,code LIMIT 1")
                    hierarchy = cur.fetchone()[0]
                t.update("vw_tww_reach", {"ch_usage_current": usage,
                                        "ch_function_hierarchic": hierarchy}, oid)
                return oid

            def snapshot(nodes):
                with conn.cursor() as cur:
                    cur.execute("SELECT wn.obj_id, s._usage_current, s._function_hierarchic, s._status "
                                "FROM tww_od.wastewater_node wn LEFT JOIN "
                                "tww_od.tww_wastewater_node_symbology s ON s.fk_wastewater_node=wn.obj_id "
                                "WHERE wn.obj_id=ANY(%s) ORDER BY wn.obj_id", (nodes,))
                    rows = cur.fetchall()
                assert len(rows) == len(nodes), rows
                return rows

            def refresh():
                t.execute("tww_app.update_wastewater_node_symbology(NULL, true)")

            def observe(label, nodes):
                incremental = snapshot(nodes)
                refresh()
                recomputed = snapshot(nodes)
                print(label, json.dumps({"incremental": incremental,
                                         "recomputed": recomputed,
                                         "mismatch": incremental != recomputed}, default=str), flush=True)
                return incremental != recomputed

            for case in ("delete_last", "delete_one", "reconnect", "disconnect"):
                a = node(case+"_A", 2600000,1200000)
                b = node(case+"_B", 2600010,1200000)
                c = node(case+"_C", 2600020,1200000)
                r = reach(case+"_AB",(2600000,1200000),(2600010,1200000),a,b)
                if case == "delete_one":
                    reach(case+"_BC",(2600010,1200000),(2600020,1200000),b,c)
                refresh()
                before = snapshot([a,b,c])
                print(case, "before", before, flush=True)
                assert any(row[1] is not None and row[2] is not None for row in before if row[0] == a), before
                if case.startswith("delete"):
                    t.delete("vw_tww_reach", r)
                    with conn.cursor() as cur:
                        cur.execute("SELECT count(*) FROM tww_od.reach WHERE obj_id=%s",(r,))
                        assert cur.fetchone()[0]==0
                elif case == "reconnect":
                    t.connect_reach(r, from_id=c)
                else:
                    t.update("vw_tww_reach", {"rp_from_fk_wastewater_networkelement": None}, r)
                observe(case,[a,b,c])
                conn.rollback()
        finally:
            conn.rollback()

if __name__ == "__main__":
    main()

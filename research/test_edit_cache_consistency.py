"""Check normal editing: incremental derived data must match a full refresh.

Uses upstream TestNetwork fixtures and the installed production PUM model.
A full refresh is an independent execution path, not a claim about all
symbology semantics. No changes to upstream production code.
"""
import os
import sys
from pathlib import Path

import psycopg

UPSTREAM = Path(__file__).resolve().parents[1] / "upstream"
sys.path.insert(0, str(UPSTREAM))
from datamodel.test.test_network import TestNetwork


def snapshot(conn, nodes, structures):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT fk_wastewater_node,_function_hierarchic,_usage_current,_status "
            "FROM tww_od.tww_wastewater_node_symbology "
            "WHERE fk_wastewater_node=ANY(%s) ORDER BY 1,2,3,4", (nodes,))
        symbology = cur.fetchall()
        cur.execute(
            "SELECT fk_wastewater_structure,fk_reach_point,label_text,azimuth "
            "FROM tww_od.tww_reach_point_label "
            "WHERE fk_wastewater_structure=ANY(%s) ORDER BY 1,2,3,4", (structures,))
        return symbology, cur.fetchall()


def refresh(conn, nodes, structures):
    with conn.cursor() as cur:
        for node in nodes:
            cur.execute("SELECT tww_app.update_wastewater_node_symbology(%s)", (node,))
        for structure in structures:
            cur.execute("SELECT tww_app.update_wastewater_structure_label(%s)", (structure,))


def check(conn, title, nodes, structures):
    incremental = snapshot(conn, nodes, structures)
    refresh(conn, nodes, structures)
    rebuilt = snapshot(conn, nodes, structures)
    print(title, "symbology_equal", incremental[0] == rebuilt[0],
          "labels_equal", incremental[1] == rebuilt[1], flush=True)
    if incremental != rebuilt:
        print("incremental", incremental, "rebuilt", rebuilt, flush=True)
    return incremental, rebuilt


def main():
    t = TestNetwork()
    with psycopg.connect(os.environ["TEKSI_DB_DSN"]) as conn:
        t.__class__.conn = conn
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT code FROM tww_vl.channel_usage_current "
                            "WHERE tww_symbology_order IS NOT NULL ORDER BY tww_symbology_order,code")
                usages = [r[0] for r in cur.fetchall()]
                cur.execute("SELECT code FROM tww_vl.channel_function_hierarchic "
                            "WHERE tww_use_in_labels IS TRUE ORDER BY tww_symbology_order,code LIMIT 1")
                hierarchy = cur.fetchone()[0]
                cur.execute("SELECT code FROM tww_vl.wastewater_structure_status WHERE vsacode=8493 LIMIT 1")
                status = cur.fetchone()[0]
            assert len(usages) >= 2
            for case in ("delete_only_reach", "delete_one_of_two", "reconnect"):
                a, b, c = [t.make_manhole(case+"_"+name, 2600000+i*10,1200000)
                           for i,name in enumerate("ABC")]
                structures=[s for s,n in (a,b,c)]
                nodes=[n for s,n in (a,b,c)]
                first, _, _=t.make_reach(case+"_first",2600000,1200000,2600010,1200000)
                t.connect_reach(first,from_id=a[1],to_id=b[1])
                t.update("vw_tww_reach", {"ch_usage_current":usages[0],
                    "ch_function_hierarchic":hierarchy,"ws_status":status}, first)
                if case == "delete_one_of_two":
                    second, _, _=t.make_reach(case+"_second",2600020,1200000,2600010,1200000)
                    t.connect_reach(second,from_id=c[1],to_id=b[1])
                    t.update("vw_tww_reach", {"ch_usage_current":usages[1],
                        "ch_function_hierarchic":hierarchy,"ws_status":status}, second)
                refresh(conn,nodes,structures)
                before=snapshot(conn,nodes,structures)
                assert any(row[2] is not None for row in before[0]), "Fixture did not establish usage"
                if case == "reconnect":
                    t.connect_reach(first,to_id=c[1])
                else:
                    t.delete("vw_tww_reach",first)
                check(conn,case,nodes,structures)
                conn.rollback()
        finally:
            conn.rollback()


if __name__=="__main__":
    main()

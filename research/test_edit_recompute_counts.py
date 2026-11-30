"""Count derived-data recomputations during ordinary edits in upstream PUM.

Instrumentation is transaction-local and adds a counter only to the existing
function bodies. It is not a wall-clock benchmark; instrumentation adds cost.
"""
import os
import re
import sys
from pathlib import Path
import psycopg

UPSTREAM=Path(__file__).resolve().parents[1]/"upstream"
sys.path.insert(0,str(UPSTREAM))
from datamodel.test.test_network import TestNetwork

def main():
    t=TestNetwork()
    with psycopg.connect(os.environ["TEKSI_DB_DSN"]) as conn:
        t.__class__.conn=conn
        try:
            a=t.make_manhole("audit_A",2600000,1200000)
            b=t.make_manhole("audit_B",2600010,1200000)
            reach,_,_=t.make_reach("audit_R",2600000,1200000,2600010,1200000)
            t.connect_reach(reach,from_id=a[1],to_id=b[1])
            with conn.cursor() as cur:
                cur.execute("CREATE TEMP TABLE edit_calls(fn text, target text, all_flag boolean)")
                for fn in ("update_wastewater_node_symbology","update_wastewater_structure_label","update_reach_point_label"):
                    cur.execute("SELECT pg_get_functiondef(%s::regprocedure)",(f"tww_app.{fn}(text,boolean)",))
                    original=cur.fetchone()[0]
                    modified,n=re.subn(r"(?m)^([ \t]*)BEGIN\b", lambda m: m.group(0)+"\n  INSERT INTO pg_temp.edit_calls VALUES ('"+fn+"', _obj_id, _all);",original,count=1)
                    assert n==1,fn
                    cur.execute(modified)

            def count(title, operation):
                with conn.cursor() as cur:
                    cur.execute("TRUNCATE pg_temp.edit_calls")
                operation()
                with conn.cursor() as cur:
                    cur.execute("SELECT fn,count(*),count(DISTINCT target),count(*) FILTER (WHERE target IS NULL AND NOT all_flag) FROM pg_temp.edit_calls GROUP BY fn ORDER BY fn")
                    print("EDIT_CALLS",title,cur.fetchall(),flush=True)
                    cur.execute("SELECT fn,target,count(*) FROM pg_temp.edit_calls WHERE target IS NOT NULL GROUP BY fn,target HAVING count(*)>1 ORDER BY fn,target")
                    print("EDIT_REPEATS",title,cur.fetchall(),flush=True)

            count("reach_remark_only",lambda:t.update("vw_tww_reach",{"remark":"ordinary edit"},reach))
            count("manhole_remark_only",lambda:t.update("vw_tww_wastewater_structure",{"remark":"ordinary edit"},a[0]))
            count("reach_insert",lambda:t.make_reach("audit_new",2600010,1200000,2600020,1200000))
            count("reach_delete",lambda:t.delete("vw_tww_reach",reach))
        finally:
            conn.rollback()

if __name__=="__main__":
    main()

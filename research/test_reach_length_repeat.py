"""Distinguish recalculation of a stored value from cumulative geometry drift.

Run six consecutive ordinary view edits on each unmodified Aletsch reach.
Compare direct base-table no-op update, 2D geometry, full EWKB, endpoint
levels and an independent evaluation of the current length formula.
"""
import os
from decimal import Decimal
import psycopg
from test_reach_length_guard import TestNetwork

def snapshot(conn,oid):
    with conn.cursor() as c:
        c.execute("""SELECT r.length_effective,
          ST_AsEWKB(r.progression3d_geometry),ST_AsEWKB(ST_Force2D(r.progression3d_geometry)),
          ST_Length(r.progression3d_geometry), a.level,b.level,
          coalesce(sqrt((NULLIF(a.level,0)-NULLIF(b.level,0))^2+
             ST_Length(r.progression3d_geometry)^2),ST_Length(r.progression3d_geometry)),
          ST_GeometryType(r.progression3d_geometry),
          ST_Z(ST_StartPoint(r.progression3d_geometry)),
          ST_Z(ST_EndPoint(r.progression3d_geometry))
          FROM tww_od.reach r LEFT JOIN tww_od.reach_point a ON a.obj_id=r.fk_reach_point_from
          LEFT JOIN tww_od.reach_point b ON b.obj_id=r.fk_reach_point_to WHERE r.obj_id=%s""",(oid,))
        return c.fetchone()

def main():
    t=TestNetwork()
    with psycopg.connect(os.environ["TEKSI_DB_DSN"]) as conn:
        t.__class__.conn=conn
        with conn.cursor() as c:
            c.execute("SELECT obj_id FROM tww_od.reach ORDER BY obj_id")
            ids=[r[0] for r in c.fetchall()]
        counts=[[0]*5 for _ in range(6)]
        direct_changed=0
        examples=[]
        for oid in ids:
            with conn.cursor() as c:
                c.execute("SAVEPOINT probe")
            first=snapshot(conn,oid)
            with conn.cursor() as c:
                c.execute("UPDATE tww_od.reach SET length_effective=length_effective WHERE obj_id=%s",(oid,))
            direct=snapshot(conn,oid)
            direct_changed+=first[0]!=direct[0]
            with conn.cursor() as c:
                c.execute("ROLLBACK TO SAVEPOINT probe")
            history=[first]
            for i in range(6):
                t.update("vw_tww_reach",{"remark":"repeat probe "+str(i)},oid)
                cur=snapshot(conn,oid)
                prev=history[-1]
                for j,changed in enumerate((prev[0]!=cur[0],prev[1]!=cur[1],prev[2]!=cur[2],prev[3]!=cur[3],prev[4:6]!=cur[4:6])):
                    counts[i][j]+=changed
                history.append(cur)
            if first[0]!=history[1][0] or any(history[i][0]!=history[i+1][0] for i in range(1,6)):
                examples.append((oid,first,direct,history))
            with conn.cursor() as c:
                c.execute("ROLLBACK TO SAVEPOINT probe")
                c.execute("RELEASE SAVEPOINT probe")
        print("DIRECT_NOOP_CHANGED",direct_changed,"OF",len(ids),flush=True)
        for i,v in enumerate(counts):
            print("REPEAT_ROUND",i+1,"length,ewkb,xy,2d_length,levels",v,flush=True)
        examples.sort(key=lambda e:abs(float(e[1][0] or 0)-float(e[3][1][0] or 0)),reverse=True)
        for oid,first,direct,h in examples[:12]:
            print("REPEAT_EXAMPLE",oid,"stored",first[0],"direct",direct[0],
                "history",[str(x[0]) for x in h],"2d_before_after",[first[3],h[1][3]],
                "levels",[str(x) for x in first[4:6]],"formula_before_after",[first[6],h[1][6]],
                "geometry_type",first[7], "endpoint_z_before_after",first[8:10],h[1][8:10],flush=True)
        conn.rollback()

if __name__=="__main__":
    main()

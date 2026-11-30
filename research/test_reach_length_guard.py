"""Test a narrow candidate guard; do not assume all length semantics.

Compare actual ordinary view updates on every Aletsch reach and genuine edits
on synthetic ordinary fixtures. Preserve the existing insert/recalculation
behavior where geometry or endpoint IDs change. All changes are rolled back.
"""
import os
import sys
from pathlib import Path
from decimal import Decimal

import psycopg

UPSTREAM=Path(__file__).resolve().parents[1]/"upstream"
sys.path.insert(0,str(UPSTREAM))
from datamodel.test.test_network import TestNetwork


def get_snapshot(conn, oid):
    with conn.cursor() as cur:
        cur.execute("""SELECT r.length_effective, ST_AsEWKB(r.progression3d_geometry),
            ST_AsEWKB(ST_Force2D(r.progression3d_geometry)), a.level, b.level,
            r.fk_reach_point_from,r.fk_reach_point_to
            FROM tww_od.reach r
            LEFT JOIN tww_od.reach_point a ON a.obj_id=r.fk_reach_point_from
            LEFT JOIN tww_od.reach_point b ON b.obj_id=r.fk_reach_point_to
            WHERE r.obj_id=%s""",(oid,))
        return cur.fetchone()


def apply_candidate(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT pg_get_functiondef('tww_app.symbology_calculate_reach_length()'::regprocedure)")
        original=cur.fetchone()[0]
        anchor="BEGIN"
        assert original.count(anchor)==1
        guard="""BEGIN
  -- Research candidate: do not overwrite an existing length on unrelated updates.
  IF TG_OP = 'UPDATE' THEN
    IF NEW.length_effective IS NOT NULL
       AND ST_AsEWKB(NEW.progression3d_geometry) IS NOT DISTINCT FROM ST_AsEWKB(OLD.progression3d_geometry)
       AND NEW.fk_reach_point_from IS NOT DISTINCT FROM OLD.fk_reach_point_from
       AND NEW.fk_reach_point_to IS NOT DISTINCT FROM OLD.fk_reach_point_to THEN
      RETURN NEW;
    END IF;
  END IF;
"""
        cur.execute(original.replace(anchor,guard,1))


def check_demo(conn,t,mode):
    with conn.cursor() as cur:
        cur.execute("SELECT obj_id FROM tww_od.reach ORDER BY obj_id")
        ids=[x[0] for x in cur.fetchall()]
    changed=[]
    geom_changed=[]
    xy_changed=[]
    levels_changed=[]
    for oid in ids:
        with conn.cursor() as cur:
            cur.execute("SAVEPOINT single_edit")
        try:
            before=get_snapshot(conn,oid)
            t.update("vw_tww_reach",{"remark":"length preservation test"},oid)
            after=get_snapshot(conn,oid)
            if before[0]!=after[0]:
                changed.append((oid,str(before[0]),str(after[0])))
            if before[1]!=after[1]:
                geom_changed.append(oid)
            if before[2]!=after[2]:
                xy_changed.append(oid)
            if before[3:5]!=after[3:5]:
                levels_changed.append(oid)
        finally:
            with conn.cursor() as cur:
                cur.execute("ROLLBACK TO SAVEPOINT single_edit")
                cur.execute("RELEASE SAVEPOINT single_edit")
    print("DEMO_REMARK",mode,"total",len(ids),"length_changed",len(changed),
          "geometry_changed",len(geom_changed),"xy_changed",len(xy_changed),
          "levels_changed",len(levels_changed),"examples",changed[:10],flush=True)
    return changed


def test_regular(conn,t,mode):
    oid,rp_from,rp_to=t.make_reach("length_probe",2600000,1200000,2600010,1200000)
    def stored():
        return get_snapshot(conn,oid)[0]
    def show(case):
        value=stored()
        print("REGULAR",mode,case,str(value),flush=True)
        return value
    values={}
    values["new_reach"]=show("new_reach")
    t.update("vw_tww_reach",{"rp_from_level":500,"rp_to_level":494},oid)
    values["elevation_edit"]=show("elevation_edit")
    t.update("vw_tww_reach",{"progression3d_geometry":t.make_line(2600000,1200000,500,2600020,1200000,494)},oid)
    values["geometry_edit"]=show("geometry_edit")
    t.update("vw_tww_reach",{"length_effective":Decimal("25.25")},oid)
    values["manual_length"]=show("manual_length")
    t.update("vw_tww_reach",{"remark":"irrelevant"},oid)
    values["after_remark"]=show("after_remark")
    a=t.make_manhole("length_node",2600000,1200000)
    t.connect_reach(oid,from_id=a[1])
    values["connect"]=show("connect")
    t.update("vw_tww_reach",{"rp_from_level":0},oid)
    values["zero_level"]=show("zero_level")
    t.update("vw_tww_reach",{"rp_from_level":None},oid)
    values["null_level"]=show("null_level")
    return values


def main():
    t=TestNetwork()
    with psycopg.connect(os.environ["TEKSI_DB_DSN"]) as conn:
        t.__class__.conn=conn
        baseline=check_demo(conn,t,"baseline")
        old=test_regular(conn,t,"baseline")
        conn.rollback()
        apply_candidate(conn)
        candidate=check_demo(conn,t,"candidate")
        new=test_regular(conn,t,"candidate")
        print("CANDIDATE_PRESERVED",len(baseline)-len(candidate),"OF",len(baseline),flush=True)
        for key in ("new_reach","elevation_edit","geometry_edit","zero_level","null_level"):
            assert old[key]==new[key],(key,old[key],new[key])
        print("GENUINE_EDIT_PARITY",True,flush=True)
        assert new["manual_length"]==Decimal("25.25")
        assert new["after_remark"]==new["manual_length"]
        # Remaining demo changes, if any, are evidence that this narrow
        # candidate needs further work, not silently excluded from results.
        conn.rollback()

if __name__=="__main__":
    main()

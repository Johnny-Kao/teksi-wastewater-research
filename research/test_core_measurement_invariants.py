"""Characterize normal-edit measurement invariants in the official data model.

Two independent candidates, not assumed bugs: depth fallback freshness and
length preservation when imported measured length differs from geometry.
All changes roll back. Aletsch counts measure this dataset only.
"""
import os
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
            with conn.cursor() as cur:
                cur.execute("""SELECT count(*), count(*) FILTER (WHERE abs(r.length_effective -
                  coalesce(sqrt((NULLIF(a.level,0)-NULLIF(b.level,0))^2+ST_Length(r.progression3d_geometry)^2),ST_Length(r.progression3d_geometry))) > 0.02)
                  FROM tww_od.reach r LEFT JOIN tww_od.reach_point a ON a.obj_id=r.fk_reach_point_from
                  LEFT JOIN tww_od.reach_point b ON b.obj_id=r.fk_reach_point_to""")
                print("DEMO_LENGTH_COUNTS",cur.fetchone(),flush=True)
                cur.execute("""SELECT r.obj_id, r.length_effective,
                  coalesce(sqrt((NULLIF(a.level,0)-NULLIF(b.level,0))^2+ST_Length(r.progression3d_geometry)^2),ST_Length(r.progression3d_geometry)) AS calculated
                  FROM tww_od.reach r LEFT JOIN tww_od.reach_point a ON a.obj_id=r.fk_reach_point_from
                  LEFT JOIN tww_od.reach_point b ON b.obj_id=r.fk_reach_point_to
                  WHERE abs(r.length_effective-coalesce(sqrt((NULLIF(a.level,0)-NULLIF(b.level,0))^2+ST_Length(r.progression3d_geometry)^2),ST_Length(r.progression3d_geometry)))>0.02
                  ORDER BY abs(r.length_effective-coalesce(sqrt((NULLIF(a.level,0)-NULLIF(b.level,0))^2+ST_Length(r.progression3d_geometry)^2),ST_Length(r.progression3d_geometry))) DESC LIMIT 10""")
                rows=cur.fetchall()
            for oid,stored,calculated in rows:
                t.update("vw_tww_reach",{"remark":"measurement invariant research"},oid)
                after=t.select("reach",oid,schema="tww_od")["length_effective"]
                print("DEMO_LENGTH_EDIT",oid,stored,calculated,after,flush=True)
                conn.rollback()

            for has_bottom in (False,True):
                ws=t.insert("vw_tww_wastewater_structure",{"identifier":"measurement_probe",
                    "situation3d_geometry":t.make_point_2d(2600000,1200000),
                    "co_level":500,"co_diameter":600,
                    "wn_bottom_level":497 if has_bottom else None})
                node=t.select("vw_tww_wastewater_structure",ws)["wn_obj_id"]
                r,_,_=t.make_reach("measurement_reach",2600000,1200000,2600020,1200000)
                t.connect_reach(r,from_id=node)
                t.update("vw_tww_reach",{"rp_from_level":498,"rp_to_level":497},r)
                t.execute("tww_app.update_depth(%s)",[ws])
                before=t.select("wastewater_structure",ws,schema="tww_od")["_depth"]
                t.update("vw_tww_reach",{"rp_from_level":496},r)
                after=t.select("wastewater_structure",ws,schema="tww_od")["_depth"]
                t.execute("tww_app.update_depth(%s)",[ws])
                rebuilt=t.select("wastewater_structure",ws,schema="tww_od")["_depth"]
                print("DEPTH_EDIT",has_bottom,"before",before,"after",after,"rebuilt",rebuilt,flush=True)
                assert float(before)==(3 if has_bottom else 2)
                assert float(rebuilt)==(3 if has_bottom else 4)
                conn.rollback()
        finally:
            conn.rollback()


if __name__=="__main__":
    main()

"""Characterize current-version length origins and downstream consequences.

Real PUM view/triggers, with supported 3D digitizing inputs. The split test
represents the documented database end state after manual level correction,
not a test of the QGIS GUI. No production code is modified.
"""
import math
import os
from decimal import Decimal
import psycopg
from test_reach_length_guard import TestNetwork


def geom(t, points):
    wkt = "LINESTRING Z (" + ",".join(" ".join(str(v) for v in p) for p in points) + ")"
    return t.execute("ST_ForceCurve(ST_GeomFromText(%s,2056))",[wkt])


def create(t, name, points, measured=None):
    row = {"identifier": name, "progression3d_geometry": geom(t, points),
           "rp_from_level": points[0][2], "rp_to_level": points[-1][2]}
    if measured is not None:
        row["length_effective"] = Decimal(measured)
    return t.insert("vw_tww_reach",row)


def snapshot(conn, oid):
    with conn.cursor() as c:
        c.execute("""SELECT r.length_effective,ST_Length(r.progression3d_geometry),
          ST_3DLength(ST_CurveToLine(r.progression3d_geometry)),
          a.level,b.level,ST_AsEWKB(r.progression3d_geometry),
          (SELECT length FROM tww_app.swmm_vw_conduits WHERE name=r.obj_id LIMIT 1)
          FROM tww_od.reach r
          LEFT JOIN tww_od.reach_point a ON a.obj_id=r.fk_reach_point_from
          LEFT JOIN tww_od.reach_point b ON b.obj_id=r.fk_reach_point_to
          WHERE r.obj_id=%s""",(oid,))
        return c.fetchone()


def report(label,s):
    print("LENGTH_PATH",label,"stored",s[0],"planar",s[1],"polyline3d",s[2],
          "levels",s[3:5],"swmm",s[6],flush=True)


def main():
    t=TestNetwork()
    with psycopg.connect(os.environ["TEKSI_DB_DSN"]) as conn:
        t.__class__.conn=conn
        for name,points in (
            ("uniform",[(2600000,1200000,500),(2600010,1200000,497),(2600020,1200000,494)]),
            ("nonuniform",[(2600000,1200000,500),(2600010,1200000,495),(2600020,1200000,494)]),
            ("short_steep_section",[(2600000,1200000,500),(2600002,1200000,495),(2600020,1200000,494)]),
            ("bent_planar",[(2600000,1200000,500),(2600010,1200000,497),(2600010,1200010,494)]),
        ):
            oid=create(t,name,points)
            before=snapshot(conn,oid)
            report(name+"_create",before)
            oracle=sum(math.dist(a,b) for a,b in zip(points,points[1:]))
            assert abs(before[2]-oracle)<1e-8,(name,before[2],oracle)
            print("POLYLINE_ORACLE",name,oracle,"error_m",float(before[0])-oracle,flush=True)
            t.update("vw_tww_reach",{"remark":"ordinary edit"},oid)
            after=snapshot(conn,oid)
            report(name+"_remark",after)
            assert before==after,(name,"ordinary edit changed new data")
            # Documented final split: first reach shortened, second inserted
            # with the split elevation corrected. This retains the full path.
            t.update("vw_tww_reach",{"progression3d_geometry":geom(t,points[:2]),
                 "rp_to_level":points[1][2]},oid)
            second=create(t,name+"_part2",points[1:])
            part1=snapshot(conn,oid)
            part2=snapshot(conn,second)
            total=part1[0]+part2[0]
            print("SPLIT_LENGTH",name,"before",before[0],"after",total,
                  "true_before",before[2],"true_after",part1[2]+part2[2],flush=True)
            assert abs(before[2]-part1[2]-part2[2])<1e-8
            conn.rollback()

        points=[(2600000,1200000,500),(2600020,1200000,494)]
        oid=create(t,"explicit_measured",points,"25.25")
        report("explicit_length_insert",snapshot(conn,oid))
        t.update("vw_tww_reach",{"length_effective":Decimal("25.25")},oid)
        report("explicit_length_update",snapshot(conn,oid))
        # Direct reach-point edits are a separate path from the view wizard.
        rp=t.select("reach",oid,schema="tww_od")["fk_reach_point_to"]
        with conn.cursor() as c:
            c.execute("UPDATE tww_od.reach_point SET level=490 WHERE obj_id=%s",(rp,))
        report("base_reachpoint_level_edit",snapshot(conn,oid))
        t.update("vw_tww_reach",{"remark":"ordinary edit after direct level"},oid)
        report("after_base_reachpoint_remark",snapshot(conn,oid))
        conn.rollback()

        # Actual export view on unchanged official example, rather than an
        # invented claim about downstream solver outputs.
        oid="ch080qwzHA001156"
        report("demo_before",snapshot(conn,oid))
        t.update("vw_tww_reach",{"remark":"export comparison"},oid)
        report("demo_after",snapshot(conn,oid))
        conn.rollback()

if __name__=="__main__":
    main()

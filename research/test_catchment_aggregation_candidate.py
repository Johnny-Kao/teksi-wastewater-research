"""Test narrow fixes to actual upstream SQL in a rollback-only official PUM DB.

The shadow materialized view retains all source SQL except the six direct
aggregates and optional main-card mapping. No production objects are dropped.
The update function is replaced transactionally and rolled back.
"""
import os
from pathlib import Path
from decimal import Decimal
import psycopg

ROOT=Path("upstream")
VIEW=ROOT/"datamodel/app/view/gep_views/vw_catchment_area_totals_aggregated.sql"
FUNCTION=ROOT/"datamodel/app/sql_functions/update_catchment_area_totals.sql"
FIELDS=("surface_area","surface_imp","surface_red","surface_dim","surface_imp_dim","surface_red_dim")
SHADOW="tww_app.research_catchment_area_totals_aggregated"

def main():
    with psycopg.connect(os.environ["TEKSI_DB_DSN"]) as conn, conn.cursor() as c:
        c.execute("""SELECT cat.obj_id,h.fk_wastewater_node FROM tww_od.catchment_area_totals cat
          JOIN tww_od.hydraulic_char_data h ON cat.fk_hydraulic_char_data=h.obj_id ORDER BY cat.obj_id LIMIT 1""")
        cat,node=c.fetchone()
        c.execute("SELECT obj_id,fk_pwwf_wastewater_node FROM tww_od.log_card ORDER BY obj_id")
        cards=c.fetchall()
        parent=next(r[0] for r in cards if r[1]==node)
        child,child2,subordinate=[r[0] for r in cards if r[0]!=parent][:3]
        c.execute("SELECT obj_id FROM tww_od.catchment_area ORDER BY obj_id")
        areas=[r[0] for r in c.fetchall()]
        sql=VIEW.read_text()
        shadow=sql.replace("tww_app.vw_catchment_area_totals_aggregated",SHADOW).replace(
            "in_app_vw_catchment_area_totals_aggregated_obj_id","research_ca_totals_idx")
        for field in FIELDS:
            old=f"sum(ca_sums_p.{field})"
            assert shadow.count(old)==1,old
            shadow=shadow.replace(old,f"max(ca_sums_p.{field})")
        old="lc.fk_main_structure::text"
        assert shadow.count(old)==1
        shadow=shadow.replace(old,"COALESCE(lc.fk_main_structure, lc.obj_id)::text")
        c.execute(shadow)
        def values(view):
            c.execute(f"""SELECT {','.join(FIELDS)},population,waste_water_production
              FROM {view} WHERE obj_id=%s""",(cat,))
            return c.fetchone()
        def probe(label,expected):
            c.execute("REFRESH MATERIALIZED VIEW tww_app.vw_catchment_area_totals_aggregated")
            c.execute("REFRESH MATERIALIZED VIEW "+SHADOW)
            baseline=values("tww_app.vw_catchment_area_totals_aggregated")
            fixed=values(SHADOW)
            print("COMPARE",label,"baseline",baseline,"fixed",fixed,"expected",expected,flush=True)
            assert fixed==expected,(label,fixed,expected)
        c.execute("UPDATE tww_od.log_card SET fk_next_special_building=NULL,fk_main_structure=NULL")
        c.execute("""UPDATE tww_od.catchment_area SET fk_special_building_ww_current=NULL,
          fk_special_building_rw_current=NULL,fk_special_building_ww_planned=NULL,
          fk_special_building_rw_planned=NULL""")
        c.execute("""UPDATE tww_od.catchment_area SET surface_area=10,
          seal_factor_rw_current=20,seal_factor_rw_planned=70,
          discharge_coefficient_rw_current=30,discharge_coefficient_rw_planned=80,
          fk_special_building_rw_current=%s,fk_special_building_rw_planned=%s
          WHERE obj_id=%s""",(parent,parent,areas[0]))
        direct=(10,2,3,10,7,8,0,0)
        probe("optional_main_unset",direct)
        # Self link is not required by contract; use it only to isolate the fanout
        # from the optional-main issue already independently exposed.
        c.execute("UPDATE tww_od.log_card SET fk_main_structure=obj_id WHERE obj_id=ANY(%s)",([parent,child,child2],))
        probe("self_main_isolated_no_upstream",direct)
        c.execute("UPDATE tww_od.log_card SET fk_next_special_building=%s WHERE obj_id=%s",(parent,child))
        probe("one_upstream",direct)
        c.execute("UPDATE tww_od.log_card SET fk_next_special_building=%s WHERE obj_id=%s",(child,child2))
        probe("two_upstream_in_chain",direct)
        c.execute("UPDATE tww_od.log_card SET fk_next_special_building=%s WHERE obj_id=%s",(parent,child2))
        probe("two_upstream_branches",direct)
        c.execute("""UPDATE tww_od.catchment_area SET surface_area=4,population_density_current=20,
          waste_water_production_current=3,fk_special_building_ww_current=%s WHERE obj_id=%s""",(child,areas[1]))
        probe("upstream_population",direct[:6]+(80,3))
        # A separate catchment at a subordinate log card belongs to the
        # explicitly designated main card; its area must be counted once.
        c.execute("UPDATE tww_od.log_card SET fk_main_structure=%s WHERE obj_id=%s",(parent,subordinate))
        c.execute("""UPDATE tww_od.catchment_area SET surface_area=5,
          seal_factor_rw_current=20,seal_factor_rw_planned=70,
          discharge_coefficient_rw_current=30,discharge_coefficient_rw_planned=80,
          fk_special_building_rw_current=%s,fk_special_building_rw_planned=%s
          WHERE obj_id=%s""",(subordinate,subordinate,areas[2]))
        probe("subordinate_direct", (15,3,Decimal("4.5"),15,Decimal("10.5"),12,80,3))
        # Independent patch to the update function: planned coefficient plus
        # optional main lookup. Leave all other behavior untouched.
        fn=FUNCTION.read_text()
        assert fn.count("seal_factor_rw_current/100*surface_area AS fimp_dim")==1
        fn=fn.replace("seal_factor_rw_current/100*surface_area AS fimp_dim",
                      "seal_factor_rw_planned/100*surface_area AS fimp_dim")
        assert fn.count("lc_1.fk_main_structure::text")==1
        fn=fn.replace("lc_1.fk_main_structure::text","COALESCE(lc_1.fk_main_structure,lc_1.obj_id)::text")
        c.execute("UPDATE tww_od.log_card SET fk_main_structure=NULL WHERE obj_id=%s",(parent,))
        c.execute(fn)
        c.execute("SELECT tww_app.update_catchment_area_totals(%s,true)",(cat,))
        c.execute(f"SELECT {','.join(FIELDS)} FROM tww_od.catchment_area_totals WHERE obj_id=%s",(cat,))
        result=c.fetchone()
        print("CANDIDATE_UPDATE_TOTALS",result,flush=True)
        assert result==(15,3,Decimal("4.5"),15,Decimal("10.5"),12),result
        # Source-first reachability: distinguish shipped layers/actions from
        # stand-alone database utilities. Print only matching snippets.
        project=ROOT/"project/teksi_wastewater.qgs"
        s=project.read_text()
        for needle in ("vw_catchment_area_totals_aggregated","update_catchment_area_totals","vw_tww_catchment_area_totals"):
            print("PROJECT_REFERENCES",needle,s.count(needle),flush=True)
            at=s.find(needle)
            if at>=0:
                print("PROJECT_FIRST",needle,s[max(0,at-140):at+180].replace("\n"," "),flush=True)
        conn.rollback()

if __name__=="__main__":
    main()

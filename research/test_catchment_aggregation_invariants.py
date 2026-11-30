"""Official PUM/Aletsch: direct catchment totals must not multiply with upstream log cards.

Read the actual materialized view and update function; manipulate existing demo
rows in a rollback-only transaction. No upstream implementation is changed.
"""
import os
from decimal import Decimal
import psycopg


def main():
    with psycopg.connect(os.environ["TEKSI_DB_DSN"]) as conn, conn.cursor() as c:
        c.execute("""SELECT cat.obj_id, h.fk_wastewater_node, h.status
          FROM tww_od.catchment_area_totals cat JOIN tww_od.hydraulic_char_data h
          ON cat.fk_hydraulic_char_data=h.obj_id ORDER BY cat.obj_id LIMIT 1""")
        cat,node,status=c.fetchone()
        c.execute("SELECT obj_id,fk_pwwf_wastewater_node,fk_main_structure,fk_next_special_building FROM tww_od.log_card ORDER BY obj_id")
        cards=c.fetchall()
        print("ORIGINAL_LOG_CARDS",cards,"CAT",cat,node,status,flush=True)
        parent=next(row[0] for row in cards if row[1]==node)
        children=[row[0] for row in cards if row[0]!=parent][:2]
        c.execute("SELECT obj_id FROM tww_od.catchment_area ORDER BY obj_id")
        areas=[row[0] for row in c.fetchall()]
        assert len(areas)>=3 and len(children)==2
        c.execute("""UPDATE tww_od.log_card SET fk_next_special_building=NULL""")
        c.execute("""UPDATE tww_od.log_card SET fk_main_structure=obj_id WHERE obj_id=ANY(%s)""",([parent]+children,))
        c.execute("""UPDATE tww_od.catchment_area SET fk_special_building_ww_current=NULL,
          fk_special_building_rw_current=NULL,fk_special_building_ww_planned=NULL,
          fk_special_building_rw_planned=NULL""")
        # One direct catchment, 10 ha, current 20% and planned 70% impervious.
        c.execute("""UPDATE tww_od.catchment_area SET surface_area=10,
          seal_factor_rw_current=20,seal_factor_rw_planned=70,
          discharge_coefficient_rw_current=30,discharge_coefficient_rw_planned=80,
          fk_special_building_rw_current=%s,fk_special_building_rw_planned=%s
          WHERE obj_id=%s RETURNING surface_area""",(parent,parent,areas[0]))
        actual_area=c.fetchone()[0]
        print("DIRECT_FIXTURE_AREA",actual_area,flush=True)
        assert actual_area==10
        def refresh(label):
            c.execute("REFRESH MATERIALIZED VIEW tww_app.vw_catchment_area_totals_aggregated")
            c.execute("""SELECT surface_area,surface_imp,surface_red,surface_dim,surface_imp_dim,surface_red_dim,
              population,waste_water_production FROM tww_app.vw_catchment_area_totals_aggregated WHERE obj_id=%s""",(cat,))
            vals=c.fetchone()
            print("AGGREGATE",label,vals,flush=True)
            return vals
        base=refresh("no_upstream")
        for i,child in enumerate(children,1):
            c.execute("UPDATE tww_od.log_card SET fk_next_special_building=%s WHERE obj_id=%s",(parent,child))
            refresh("upstream_count_"+str(i))
        # Add an upstream wastewater catchment, which should change population
        # but not the parent's direct area metrics.
        c.execute("""UPDATE tww_od.catchment_area SET surface_area=4,
          population_density_current=20,waste_water_production_current=3,
          fk_special_building_ww_current=%s WHERE obj_id=%s""",(children[0],areas[1]))
        last=refresh("with_upstream_wastewater")
        print("DIRECT_EXPECTED",(10,2,3,10,7,8),"UPSTREAM_POP_EXPECTED",80,flush=True)
        c.execute("SAVEPOINT updater")
        try:
            c.execute("SELECT tww_app.update_catchment_area_totals(%s,true)",(cat,))
            c.execute("""SELECT surface_area,surface_imp,surface_red,surface_dim,surface_imp_dim,surface_red_dim
              FROM tww_od.catchment_area_totals WHERE obj_id=%s""",(cat,))
            print("STORED_TOTALS_AFTER_UPDATE",c.fetchone(),"EXPECTED",(10,2,3,10,7,8),flush=True)
        except psycopg.Error as exc:
            print("UPDATE_FUNCTION_ERROR",str(exc),flush=True)
            c.execute("ROLLBACK TO SAVEPOINT updater")
        conn.rollback()


if __name__=="__main__":
    main()

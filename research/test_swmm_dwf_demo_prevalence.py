"""Measure DWF trigger prevalence in the upstream Aletsch demo data, not synthetic fixtures."""
import os
import json
import psycopg

SQL = """
WITH rows AS (
  SELECT ca.obj_id AS catchment, x.mode, x.node, x.expected,
    CASE WHEN ca.fk_wastewater_networkelement_ww_current IS NOT NULL THEN
       COALESCE(ca.waste_water_production_current,
          COALESCE(ca.population_density_current,0) *
          CASE WHEN ca.surface_area IS NOT NULL AND ca.surface_area != 0 THEN ca.surface_area
               ELSE ST_Area(ca.perimeter_geometry)/10000 END * 160 / 86400)
    WHEN ca.fk_wastewater_networkelement_ww_planned IS NOT NULL THEN
       COALESCE(ca.waste_water_production_planned,
          COALESCE(ca.population_density_planned,0) *
          CASE WHEN ca.surface_area IS NOT NULL AND ca.surface_area != 0 THEN ca.surface_area
               ELSE ST_Area(ca.perimeter_geometry)/10000 END * 160 / 86400)
    ELSE 0 END AS baseline
  FROM tww_od.catchment_area ca
  CROSS JOIN LATERAL (VALUES
    ('rw_current',ca.fk_wastewater_networkelement_rw_current,0::double precision),
    ('rw_planned',ca.fk_wastewater_networkelement_rw_planned,0::double precision),
    ('ww_current',ca.fk_wastewater_networkelement_ww_current,
      COALESCE(ca.waste_water_production_current,
         COALESCE(ca.population_density_current,0) *
         CASE WHEN ca.surface_area IS NOT NULL AND ca.surface_area != 0 THEN ca.surface_area
              ELSE ST_Area(ca.perimeter_geometry)/10000 END * 160 / 86400)),
    ('ww_planned',ca.fk_wastewater_networkelement_ww_planned,
      COALESCE(ca.waste_water_production_planned,
         COALESCE(ca.population_density_planned,0) *
         CASE WHEN ca.surface_area IS NOT NULL AND ca.surface_area != 0 THEN ca.surface_area
              ELSE ST_Area(ca.perimeter_geometry)/10000 END * 160 / 86400))
    ) AS x(mode,node,expected)
  WHERE x.node IS NOT NULL
)
SELECT mode, count(*) AS connected_rows,
       count(*) FILTER (WHERE baseline IS DISTINCT FROM expected
          AND (baseline IS NULL OR expected IS NULL OR abs(baseline-expected)>1e-9)) AS affected_rows,
       count(DISTINCT catchment) AS catchments,
       sum(baseline) AS baseline_lps, sum(expected) AS expected_lps,
       sum(abs(baseline-expected)) AS absolute_error_lps
FROM rows GROUP BY mode ORDER BY mode
"""

with psycopg.connect(os.environ["TEKSI_DB_DSN"], row_factory=psycopg.rows.dict_row) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS catchments FROM tww_od.catchment_area")
        count=cur.fetchone()["catchments"]
        assert count > 0, "Demo data has no catchment areas; cannot assess prevalence"
        print("DEMO_CATCHMENTS", count, flush=True)
        cur.execute("SELECT state, count(*) AS rows, sum(baseline) AS baseline_lps FROM tww_app.swmm_vw_dwf GROUP BY state ORDER BY state")
        actual=cur.fetchall()
        print("ACTUAL_DWF_VIEW",json.dumps(actual, default=str),flush=True)
        cur.execute(SQL)
        result=cur.fetchall()
        print("DWF_PREVALENCE",json.dumps(result, default=str),flush=True)
        assert sum(r["connected_rows"] for r in result) == sum(r["rows"] for r in actual), "Row count differs from installed DWF view"
        assert abs(sum(float(r["baseline_lps"] or 0) for r in result) - sum(float(r["baseline_lps"] or 0) for r in actual)) < 1e-6, "Original baseline calculation does not match installed view"
        cur.execute("SELECT state, count(*) AS duplicate_node_groups FROM (SELECT state,node FROM tww_app.swmm_vw_dwf GROUP BY state,node HAVING count(*)>1) AS d GROUP BY state ORDER BY state")
        print("DUPLICATE_NODE_GROUPS",json.dumps(cur.fetchall(),default=str),flush=True)

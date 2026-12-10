"""Reconstruct restore-safe C4 from the exact C3 staging tree, not upstream main."""
from pathlib import Path
import subprocess
import sys

root = Path(sys.argv[1])
view = root / "datamodel/app/view/gep_views/vw_catchment_area_totals_aggregated.sql"
helper = root / "datamodel/app/sql_functions/log_card_topology.sql"
writer = root / "datamodel/app/sql_functions/update_catchment_area_totals.sql"

def replace(source, old, new):
    assert source.count(old) == 1, old
    return source.replace(old, new)

s = view.read_text()
s = replace(s, "        )\n\t SELECT", """        ),
        unrooted_cards AS MATERIALIZED (
          SELECT lc.obj_id, lc.fk_pwwf_wastewater_node
          FROM tww_od.log_card lc
          WHERE NOT EXISTS (SELECT 1 FROM log_card_tree r WHERE r.obj_id = lc.obj_id)
        ),
        unrooted_nodes AS (
          SELECT DISTINCT fk_pwwf_wastewater_node AS obj_id
          FROM unrooted_cards
          WHERE fk_pwwf_wastewater_node IS NOT NULL
        )
\t SELECT""")
s = replace(s, "\t\t, ca_agg.waste_water_production_dim\n\t FROM", "\t\t, ca_agg.waste_water_production_dim\n\t\t, invalid_node.obj_id IS NULL AS topology_valid\n\t FROM")
s = replace(s, "     LEFT JOIN (\n\t   WITH log_card_agg", "     LEFT JOIN unrooted_nodes invalid_node ON invalid_node.obj_id = wn.obj_id\n     LEFT JOIN (\n\t   WITH log_card_agg")
s = replace(s, """        ON ca_agg.fk_pwwf_wastewater_node::text = wn.obj_id::text
   WHERE (SELECT tww_app.assert_log_card_topology(
       CASE WHEN (SELECT count(*) FROM log_card_tree) <> (SELECT count(*) FROM tww_od.log_card)
       THEN (SELECT string_agg(lc.obj_id::text, ', ' ORDER BY lc.obj_id)
             FROM tww_od.log_card lc
             WHERE NOT EXISTS (SELECT 1 FROM log_card_tree r WHERE r.obj_id = lc.obj_id))
       END))
   WITH NO DATA;""", """        ON ca_agg.fk_pwwf_wastewater_node::text = wn.obj_id::text
        AND invalid_node.obj_id IS NULL
   WHERE (SELECT tww_app.warn_log_card_topology(
       (SELECT string_agg(obj_id::text, ', ' ORDER BY obj_id) FROM unrooted_cards)))
   WITH DATA;""")
s = s[:s.index("\nDO $$\n")].rstrip() + "\n"
view.write_text(s)
s = helper.read_text()
s = replace(s, "assert_log_card_topology", "warn_log_card_topology")
s = replace(s, """        RAISE EXCEPTION 'Log card downstream chains do not terminate: %', invalid_ids
            USING ERRCODE = '23514', CONSTRAINT = 'log_card_downstream_terminates';""",
            """        RAISE WARNING 'GEP totals unavailable for non-terminating log card chains: %', invalid_ids;""")
helper.write_text(s)
# Only the explicit writer of persistent totals should reject an invalid result.
s = writer.read_text()
s = replace(s, "REFRESH MATERIALIZED VIEW tww_app.vw_catchment_area_totals_aggregated WITH DATA;", """REFRESH MATERIALIZED VIEW tww_app.vw_catchment_area_totals_aggregated WITH DATA;
IF EXISTS (SELECT 1 FROM tww_app.vw_catchment_area_totals_aggregated WHERE NOT topology_valid) THEN
    RAISE EXCEPTION 'Cannot update stored catchment totals: invalid log card topology';
END IF;""")
writer.write_text(s)
# C4 builds populated views on upgrades, so the C3-specific helper modification is unnecessary.
subprocess.run(["git", "-C", str(root), "restore", "--source=731ce6ae2caff045ac461725b0a9cfdf04b42535", "--", "datamodel/app/sql_functions/meta_functions.sql"], check=True)

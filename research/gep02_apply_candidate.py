"""Apply the research-only candidate to an exact upstream checkout."""
from pathlib import Path
import sys

root = Path(sys.argv[1])
variant = sys.argv[2] if len(sys.argv) > 2 else 'entrypoints'
assert variant in ('entrypoints', 'view', 'reuse')
sql_dir = root / "datamodel/app/sql_functions"
helper = """-- Every downstream chain in the GEP aggregation must end at NULL.
CREATE OR REPLACE FUNCTION tww_app.log_card_unrooted_ids()
RETURNS TABLE(obj_id text)
LANGUAGE sql STABLE AS $$
    WITH RECURSIVE rooted(obj_id) AS (
        SELECT lc.obj_id FROM tww_od.log_card lc
        WHERE lc.fk_next_special_building IS NULL
        UNION ALL
        SELECT lc.obj_id FROM tww_od.log_card lc
        JOIN rooted r ON lc.fk_next_special_building = r.obj_id
    )
    SELECT lc.obj_id::text FROM tww_od.log_card lc
    WHERE NOT EXISTS (SELECT 1 FROM rooted r WHERE r.obj_id = lc.obj_id)
    ORDER BY lc.obj_id;
$$;

CREATE OR REPLACE FUNCTION tww_app.assert_log_card_topology()
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    invalid_ids text;
BEGIN
    SELECT string_agg(obj_id, ', ') INTO invalid_ids
    FROM tww_app.log_card_unrooted_ids();
    IF invalid_ids IS NOT NULL THEN
        RAISE EXCEPTION 'Log card downstream chains do not terminate: %', invalid_ids
            USING ERRCODE = '23514';
    END IF;
END;
$$;
"""
if variant == 'view':
    helper = helper.replace('RETURNS void LANGUAGE plpgsql AS $$', 'RETURNS boolean LANGUAGE plpgsql STABLE AS $$').replace('    END IF;\nEND;', '    END IF;\n    RETURN true;\nEND;')
if variant == 'reuse':
    helper = helper[:helper.index("CREATE OR REPLACE FUNCTION tww_app.assert_log_card_topology()")] + """CREATE OR REPLACE FUNCTION tww_app.assert_log_card_topology(invalid_ids text)
RETURNS boolean LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF invalid_ids IS NOT NULL THEN
        RAISE EXCEPTION 'Log card downstream chains do not terminate: %', invalid_ids
            USING ERRCODE = '23514';
    END IF;
    RETURN true;
END;
$$;
"""
(sql_dir / "log_card_topology.sql").write_text(helper)

def replace(path, before, after):
    text = path.read_text()
    assert text.count(before) == 1, (path, before)
    path.write_text(text.replace(before, after, 1))

if variant == 'entrypoints':
    replace(sql_dir / "update_catchment_area_totals.sql",
            "REFRESH MATERIALIZED VIEW tww_app.vw_catchment_area_totals_aggregated WITH DATA;",
            "PERFORM tww_app.assert_log_card_topology();\n\nREFRESH MATERIALIZED VIEW tww_app.vw_catchment_area_totals_aggregated WITH DATA;")
    replace(sql_dir / "meta_functions.sql",
            "            EXECUTE format('SELECT COUNT(*) FROM %I.%I'",
            "            IF mv_record.schemaname = 'tww_app' AND mv_record.matviewname = 'vw_catchment_area_totals_aggregated' THEN\n                PERFORM tww_app.assert_log_card_topology();\n            END IF;\n            EXECUTE format('SELECT COUNT(*) FROM %I.%I'")
elif variant == 'view':
    replace(root / "datamodel/app/view/gep_views/vw_catchment_area_totals_aggregated.sql",
            "   WITH DATA;",
            "   WHERE tww_app.assert_log_card_topology()\n   WITH DATA;")
else:
    # Hoist the existing recursive CTE to the outer query; use its already
    # materialized result for both the original aggregation and the guard.
    path = root / "datamodel/app/view/gep_views/vw_catchment_area_totals_aggregated.sql"
    text = path.read_text()
    start = text.index("WITH RECURSIVE log_card_tree AS")
    end = text.index(", log_card_agg as(", start)
    tree = text[start:end].rstrip()
    text = text[:start] + "WITH log_card_agg as(" + text[end + len(", log_card_agg as("):]
    anchor = "CREATE MATERIALIZED VIEW tww_app.vw_catchment_area_totals_aggregated AS\n"
    assert text.count(anchor) == 1
    text = text.replace(anchor, anchor + tree + "\n", 1)
    anchor = "   WITH DATA;"
    assert text.count(anchor) == 1
    text = text.replace(anchor, """   WHERE (SELECT tww_app.assert_log_card_topology(
       CASE WHEN (SELECT count(*) FROM log_card_tree) <> (SELECT count(*) FROM tww_od.log_card)
       THEN (SELECT string_agg(lc.obj_id::text, ', ' ORDER BY lc.obj_id)
             FROM tww_od.log_card lc
             WHERE NOT EXISTS (SELECT 1 FROM log_card_tree r WHERE r.obj_id = lc.obj_id))
       END))
   WITH DATA;""", 1)
    path.write_text(text)
checker = root / "plugin/teksi_wastewater/utils/database_utils.py"
replace(checker, "            # Add other checks here",
        "            (\"log_card_topology\", self._check_log_card_topology),\n            # Add other checks here")
replace(checker, "    def _check_subclass_counts(self, raise_err=False):",
        """    def _check_log_card_topology(self):
        if config.MODEL_NAME_DSS not in self.models:
            return (False, "", 0)
        rows = DatabaseUtils.fetchall("SELECT obj_id FROM tww_app.log_card_unrooted_ids()")
        if not rows:
            return (False, "", 0)
        ids = ", ".join(row[0] for row in rows)
        return (True, f"Log card downstream chains do not terminate: {ids}", len(rows))

    def _check_subclass_counts(self, raise_err=False):""")

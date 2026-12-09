-- Compare preserving the view's OLD parent key before the physical deletion.
-- Candidate C is removed to isolate the alternative.
DROP TRIGGER research_reselect_deleted_main_node ON tww_od.wastewater_structure;
DROP FUNCTION tww_app.research_reselect_deleted_main_node();

CREATE OR REPLACE FUNCTION tww_app.ft_vw_tww_wastewater_node_DELETE()
RETURNS trigger AS $BODY$
DECLARE
  structure_id text := OLD.fk_wastewater_structure;
BEGIN
  DELETE FROM tww_od.wastewater_networkelement WHERE obj_id = OLD.obj_id;
  IF structure_id IS NOT NULL THEN
    PERFORM tww_app.wastewater_structure_update_fk_main_wastewater_node(structure_id);
  END IF;
  RETURN OLD;
END; $BODY$ LANGUAGE plpgsql VOLATILE;

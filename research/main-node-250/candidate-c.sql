-- Research candidate C: respond to the loss of a main node, not a
-- lookup through a networkelement which might already have been deleted.
-- Install on a disposable official TEKSI database only.
CREATE OR REPLACE FUNCTION tww_app.research_reselect_deleted_main_node()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  -- Preserve intentional clearing while the previous node still exists.
  IF EXISTS (
    SELECT 1 FROM tww_od.wastewater_node WHERE obj_id = OLD.fk_main_wastewater_node
  ) THEN
    RETURN NEW;
  END IF;

  -- This existing helper is scoped to one structure and preserves a non-null main.
  PERFORM tww_app.wastewater_structure_update_fk_main_wastewater_node(NEW.obj_id);
  RETURN NEW;
END;
$$;

CREATE TRIGGER research_reselect_deleted_main_node
AFTER UPDATE OF fk_main_wastewater_node ON tww_od.wastewater_structure
FOR EACH ROW
WHEN (OLD.fk_main_wastewater_node IS NOT NULL AND NEW.fk_main_wastewater_node IS NULL)
EXECUTE FUNCTION tww_app.research_reselect_deleted_main_node();

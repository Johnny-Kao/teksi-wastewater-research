\set ON_ERROR_STOP on
BEGIN;
SELECT set_config('research.variant', :'variant', true);
CREATE TEMP TABLE event_trace (
  seq bigint GENERATED ALWAYS AS IDENTITY,
  stage text,
  node_id text,
  parent_present boolean,
  node_present boolean,
  main_id text
);
CREATE FUNCTION pg_temp.trace_main_node() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE n text; m text; s text;
BEGIN
  IF TG_TABLE_NAME = 'wastewater_structure' THEN
    n := OLD.fk_main_wastewater_node;
    m := NEW.fk_main_wastewater_node;
  ELSE
    n := OLD.obj_id;
    SELECT fk_wastewater_structure INTO s
      FROM tww_od.wastewater_networkelement WHERE obj_id = n;
    IF s IS NOT NULL THEN
      SELECT fk_main_wastewater_node INTO m
        FROM tww_od.wastewater_structure WHERE obj_id = s;
    END IF;
  END IF;
  IF n IS NOT NULL THEN
    INSERT INTO event_trace(stage,node_id,parent_present,node_present,main_id)
    VALUES (TG_TABLE_NAME || ':' || TG_WHEN || ':' || TG_OP,n,
      EXISTS(SELECT 1 FROM tww_od.wastewater_networkelement WHERE obj_id=n),
      EXISTS(SELECT 1 FROM tww_od.wastewater_node WHERE obj_id=n),m);
  END IF;
  RETURN NULL;
END;
$$;
CREATE TRIGGER research_trace_parent_before BEFORE DELETE ON tww_od.wastewater_networkelement
FOR EACH ROW EXECUTE FUNCTION pg_temp.trace_main_node();
CREATE TRIGGER research_trace_node_after AFTER DELETE ON tww_od.wastewater_node
FOR EACH ROW EXECUTE FUNCTION pg_temp.trace_main_node();
CREATE TRIGGER research_trace_structure AFTER UPDATE OF fk_main_wastewater_node ON tww_od.wastewater_structure
FOR EACH ROW EXECUTE FUNCTION pg_temp.trace_main_node();
-- BEFORE DELETE tracing is observational only: return OLD, not NULL.
CREATE OR REPLACE FUNCTION pg_temp.trace_main_node() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE n text; m text; s text;
BEGIN
  IF TG_TABLE_NAME = 'wastewater_structure' THEN
    n := OLD.fk_main_wastewater_node;
    m := NEW.fk_main_wastewater_node;
  ELSE
    n := OLD.obj_id;
    SELECT fk_wastewater_structure INTO s
      FROM tww_od.wastewater_networkelement WHERE obj_id = n;
    IF s IS NOT NULL THEN
      SELECT fk_main_wastewater_node INTO m
        FROM tww_od.wastewater_structure WHERE obj_id = s;
    END IF;
  END IF;
  IF n IS NOT NULL THEN
    INSERT INTO event_trace(stage,node_id,parent_present,node_present,main_id)
    VALUES (TG_TABLE_NAME || ':' || TG_WHEN || ':' || TG_OP,n,
      EXISTS(SELECT 1 FROM tww_od.wastewater_networkelement WHERE obj_id=n),
      EXISTS(SELECT 1 FROM tww_od.wastewater_node WHERE obj_id=n),m);
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END;
$$;

-- Use the production structure and node views, not a synthetic schema.
DO $$
DECLARE
  variant text := current_setting('research.variant');
  scenario text;
  sid text;
  a text;
  b text;
  c text;
  actual text;
  expected text;
  unrelated text;
  unrelated_node text;
  before_nodes jsonb;
  before_record jsonb;
  after_record jsonb;
  survivor text;
  removed text[];
BEGIN
  INSERT INTO tww_app.vw_tww_wastewater_structure
    (identifier, ws_type, situation3d_geometry, wn_bottom_level, co_level)
  VALUES ('R250_UNRELATED','manhole', ST_SetSRID(ST_MakePoint(2600100,1200100),2056),400,405)
  RETURNING obj_id, wn_obj_id INTO unrelated, unrelated_node;
  IF unrelated_node IS NULL THEN RAISE EXCEPTION 'Fixture has no main node'; END IF;
  UPDATE tww_od.wastewater_structure SET fk_main_wastewater_node=NULL WHERE obj_id=unrelated;

  FOREACH scenario IN ARRAY ARRAY['qgis_main','parent_main','child_main','non_main','three_nodes','last_node','batch_delete','whole_structure','intentional_clear','delete_all','sequential_main','manual_reassign'] LOOP
    INSERT INTO tww_app.vw_tww_wastewater_structure
      (identifier, ws_type, situation3d_geometry, wn_bottom_level, co_level)
    VALUES ('R250_'||left(scenario,14),'manhole',ST_SetSRID(ST_MakePoint(2600000,1200000),2056),400,405)
    RETURNING obj_id, wn_obj_id INTO sid,a;
    IF sid IS NULL OR a IS NULL THEN RAISE EXCEPTION 'Fixture did not create structure and node: %',scenario; END IF;
    b := NULL; c := NULL;
    IF scenario <> 'last_node' THEN
      INSERT INTO tww_app.vw_tww_wastewater_node
        (identifier,fk_wastewater_structure,situation3d_geometry,bottom_level)
      VALUES ('R250_B_'||left(scenario,12),sid,ST_SetSRID(ST_MakePoint(2600001,1200001,401),2056),401)
      RETURNING obj_id INTO b;
    END IF;
    IF scenario IN ('three_nodes','batch_delete','sequential_main') THEN
      INSERT INTO tww_app.vw_tww_wastewater_node
        (identifier,fk_wastewater_structure,situation3d_geometry,bottom_level)
      VALUES ('R250_C_'||left(scenario,12),sid,ST_SetSRID(ST_MakePoint(2600002,1200002,402),2056),402)
      RETURNING obj_id INTO c;
    END IF;
    SELECT fk_main_wastewater_node INTO actual FROM tww_od.wastewater_structure WHERE obj_id=sid;
    IF actual IS DISTINCT FROM a THEN RAISE EXCEPTION 'Fixture main not A in %: % <> %',scenario,actual,a; END IF;
    IF b IS NOT NULL AND NOT EXISTS (SELECT 1 FROM tww_od.wastewater_networkelement WHERE obj_id=b AND fk_wastewater_structure=sid) THEN
      RAISE EXCEPTION 'Fixture node B not associated with structure';
    END IF;
    -- Capture all persisted node and networkelement attributes before deletion.
    SELECT jsonb_object_agg(wn.obj_id, jsonb_build_object('node',to_jsonb(wn),'networkelement',to_jsonb(ne)))
    INTO before_nodes
    FROM tww_od.wastewater_node wn
    JOIN tww_od.wastewater_networkelement ne ON ne.obj_id=wn.obj_id
    WHERE wn.obj_id IN (a,b,c);
    removed := CASE scenario
      WHEN 'non_main' THEN ARRAY[b]
      WHEN 'intentional_clear' THEN ARRAY[]::text[]
      WHEN 'delete_all' THEN ARRAY[a,b]
      WHEN 'batch_delete' THEN ARRAY[a,b]
      WHEN 'sequential_main' THEN ARRAY[a,LEAST(b,c)]
      ELSE ARRAY[a]
    END;
    CASE scenario
      WHEN 'qgis_main' THEN
        DELETE FROM tww_app.vw_tww_wastewater_node WHERE obj_id=a;
        expected := b;
      WHEN 'parent_main' THEN
        DELETE FROM tww_od.wastewater_networkelement WHERE obj_id=a;
        expected := b;
      WHEN 'child_main' THEN
        DELETE FROM tww_od.wastewater_node WHERE obj_id=a;
        expected := b;
      WHEN 'non_main' THEN
        DELETE FROM tww_app.vw_tww_wastewater_node WHERE obj_id=b;
        expected := a;
      WHEN 'three_nodes' THEN
        DELETE FROM tww_app.vw_tww_wastewater_node WHERE obj_id=a;
        expected := LEAST(b,c);
      WHEN 'last_node' THEN
        DELETE FROM tww_app.vw_tww_wastewater_node WHERE obj_id=a;
        expected := NULL;
      WHEN 'batch_delete' THEN
        DELETE FROM tww_od.wastewater_networkelement WHERE obj_id IN (a,b);
        expected := c;
      WHEN 'whole_structure' THEN
        DELETE FROM tww_od.wastewater_structure WHERE obj_id=sid;
        IF EXISTS(SELECT 1 FROM tww_od.wastewater_structure WHERE obj_id=sid)
           OR EXISTS(SELECT 1 FROM tww_od.wastewater_node WHERE obj_id IN (a,b)) THEN
          RAISE EXCEPTION 'Whole-structure cascade left records';
        END IF;
        RAISE NOTICE 'PASS % %',variant,scenario;
        CONTINUE;
      WHEN 'delete_all' THEN
        DELETE FROM tww_od.wastewater_networkelement WHERE obj_id IN (a,b);
        expected := NULL;
        IF EXISTS(SELECT 1 FROM tww_od.wastewater_node WHERE obj_id IN (a,b)) THEN
          RAISE EXCEPTION 'Batch delete left nodes';
        END IF;
      WHEN 'sequential_main' THEN
        DELETE FROM tww_app.vw_tww_wastewater_node WHERE obj_id=a;
        SELECT fk_main_wastewater_node INTO actual FROM tww_od.wastewater_structure WHERE obj_id=sid;
        IF variant='candidate' AND actual IS DISTINCT FROM LEAST(b,c) THEN
          RAISE EXCEPTION 'First sequential delete selected % rather than %',actual,LEAST(b,c);
        END IF;
        DELETE FROM tww_app.vw_tww_wastewater_node WHERE obj_id=LEAST(b,c);
        expected := GREATEST(b,c);
      WHEN 'manual_reassign' THEN
        UPDATE tww_od.wastewater_structure SET fk_main_wastewater_node=b WHERE obj_id=sid;
        DELETE FROM tww_app.vw_tww_wastewater_node WHERE obj_id=a;
        expected := b;
      WHEN 'intentional_clear' THEN
        UPDATE tww_od.wastewater_structure SET fk_main_wastewater_node=NULL WHERE obj_id=sid;
        expected := NULL;
    END CASE;
    SELECT fk_main_wastewater_node INTO actual FROM tww_od.wastewater_structure WHERE obj_id=sid;
    IF NOT FOUND THEN RAISE EXCEPTION 'Structure disappeared in %',scenario; END IF;
    IF scenario IN ('qgis_main','parent_main','three_nodes','last_node','batch_delete','child_main')
       AND EXISTS(SELECT 1 FROM tww_od.wastewater_node WHERE obj_id=a) THEN
      RAISE EXCEPTION 'Deleted node A still present in %',scenario;
    END IF;
    IF variant='baseline' AND scenario IN ('qgis_main','parent_main','child_main','three_nodes','batch_delete','sequential_main') THEN
      IF actual IS NOT NULL OR expected IS NULL THEN
        RAISE EXCEPTION 'Baseline differs from hypothesized defect in %: actual %, correct %',scenario,actual,expected;
      END IF;
      RAISE NOTICE 'RED reproduced %: actual NULL, correct %',scenario,expected;
    ELSE
      IF actual IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'FAIL % % actual %, expected %',variant,scenario,actual,expected;
      END IF;
      RAISE NOTICE 'PASS % %: main=%',variant,scenario,actual;
    END IF;
    IF expected IS NOT NULL AND variant='candidate' AND NOT EXISTS (
      SELECT 1 FROM tww_od.wastewater_node wn
      JOIN tww_od.wastewater_networkelement ne ON ne.obj_id=wn.obj_id
      WHERE wn.obj_id=actual AND ne.fk_wastewater_structure=sid
    ) THEN
      RAISE EXCEPTION 'Selected main does not belong to surviving structure in %',scenario;
    END IF;
    -- Verify every expected survivor, not only the promoted main.
    FOREACH survivor IN ARRAY ARRAY[a,b,c] LOOP
      IF survivor IS NULL OR survivor = ANY(removed) THEN CONTINUE; END IF;
      before_record := before_nodes->survivor;
      SELECT jsonb_build_object('node',to_jsonb(wn),'networkelement',to_jsonb(ne))
      INTO after_record
      FROM tww_od.wastewater_node wn
      JOIN tww_od.wastewater_networkelement ne ON ne.obj_id=wn.obj_id
      WHERE wn.obj_id=survivor;
      IF before_record IS NULL OR after_record IS DISTINCT FROM before_record THEN
        RAISE EXCEPTION 'Attribute integrity failure % % node % before % after %',
          variant,scenario,survivor,before_record,after_record;
      END IF;
    END LOOP;
    -- The structure view must display the replacement node's real values
    -- and its position, rather than those of the deleted main or cover.
    IF actual IS NOT NULL AND NOT EXISTS (
      SELECT 1
      FROM tww_app.vw_tww_wastewater_structure v
      JOIN tww_od.wastewater_node wn ON wn.obj_id=actual
      WHERE v.obj_id=sid
        AND v.wn_obj_id=actual
        AND v.wn_bottom_level IS NOT DISTINCT FROM wn.bottom_level
        AND ST_Equals(v.situation3d_geometry,ST_Force2D(wn.situation3d_geometry))
    ) THEN
      RAISE EXCEPTION 'Structure view projection mismatch % %',variant,scenario;
    END IF;
    RAISE NOTICE 'PASS attribute integrity % %',variant,scenario;
    IF scenario='qgis_main' THEN
      IF NOT EXISTS(SELECT 1 FROM event_trace WHERE node_id=a AND stage='wastewater_networkelement:BEFORE:DELETE' AND parent_present)
         OR NOT EXISTS(SELECT 1 FROM event_trace WHERE node_id=a AND stage='wastewater_node:AFTER:DELETE' AND NOT parent_present) THEN
        RAISE EXCEPTION 'Expected parent-key disappearance not observed';
      END IF;
      RAISE NOTICE 'TRACE confirmed parent lookup unavailable during child AFTER DELETE';
    END IF;
    IF (SELECT fk_main_wastewater_node FROM tww_od.wastewater_structure WHERE obj_id=unrelated) IS NOT NULL THEN
      RAISE EXCEPTION 'Unrelated structure unexpectedly changed';
    END IF;
  END LOOP;
END;
$$;
SET CONSTRAINTS ALL IMMEDIATE;
TABLE event_trace;
ROLLBACK;

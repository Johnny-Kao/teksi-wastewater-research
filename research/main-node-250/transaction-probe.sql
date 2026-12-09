\set ON_ERROR_STOP on
SELECT set_config('research.variant', :'variant', false);

-- Create committed fixture to ensure rollback tests do not merely remove setup.
BEGIN;
INSERT INTO tww_app.vw_tww_wastewater_structure
  (identifier, ws_type, situation3d_geometry, wn_bottom_level, co_level)
VALUES ('R250_TX','manhole',ST_SetSRID(ST_MakePoint(2600000,1200000),2056),400,405)
RETURNING obj_id AS sid, wn_obj_id AS a \gset
INSERT INTO tww_app.vw_tww_wastewater_node
  (identifier,fk_wastewater_structure,situation3d_geometry,bottom_level)
VALUES ('R250_TX_B',:'sid',ST_SetSRID(ST_MakePoint(2600001,1200001,401),2056),401)
RETURNING obj_id AS b \gset
SELECT set_config('research.sid', :'sid', false),
       set_config('research.a', :'a', false),
       set_config('research.b', :'b', false);
COMMIT;

CREATE FUNCTION pg_temp.assert_state(wanted text, node_present boolean)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  sid text := current_setting('research.sid');
  a text := current_setting('research.a');
  b text := current_setting('research.b');
  expected text := CASE wanted WHEN 'A' THEN a WHEN 'B' THEN b ELSE NULL END;
  actual text;
BEGIN
  SELECT fk_main_wastewater_node INTO actual FROM tww_od.wastewater_structure WHERE obj_id=sid;
  IF NOT FOUND OR actual IS DISTINCT FROM expected THEN
    RAISE EXCEPTION 'Main expected %, got %', expected, actual;
  END IF;
  IF (EXISTS(SELECT 1 FROM tww_od.wastewater_node WHERE obj_id=a)) IS DISTINCT FROM node_present
     OR (EXISTS(SELECT 1 FROM tww_od.wastewater_networkelement WHERE obj_id=a)) IS DISTINCT FROM node_present
     OR NOT EXISTS (SELECT 1 FROM tww_od.wastewater_node WHERE obj_id=b) THEN
    RAISE EXCEPTION 'Node or parent lifecycle mismatch';
  END IF;
END;
$$;

BEGIN;
SAVEPOINT undo_delete;
DELETE FROM tww_app.vw_tww_wastewater_node WHERE obj_id=:'a';
SELECT pg_temp.assert_state('B',false);
ROLLBACK TO SAVEPOINT undo_delete;
SELECT pg_temp.assert_state('A',true);
\echo PASS savepoint undo restores both tables and original main
COMMIT;
SELECT pg_temp.assert_state('A',true);

BEGIN;
DELETE FROM tww_app.vw_tww_wastewater_node WHERE obj_id=:'a';
SELECT pg_temp.assert_state('B',false);
ROLLBACK;
SELECT pg_temp.assert_state('A',true);
\echo PASS full transaction rollback restores original state

BEGIN;
DELETE FROM tww_app.vw_tww_wastewater_node WHERE obj_id=:'a';
SELECT pg_temp.assert_state('B',false);
COMMIT;
SELECT pg_temp.assert_state('B',false);
\echo PASS save commits physical deletion and replacement together

DELETE FROM tww_od.wastewater_structure WHERE obj_id=:'sid';

-- Test entry-point coverage: view-only fix is intentionally expected to
-- miss direct parent deletion; C must handle it.
BEGIN;
INSERT INTO tww_app.vw_tww_wastewater_structure
  (identifier,ws_type,situation3d_geometry,wn_bottom_level,co_level)
VALUES ('R250_DIRECT','manhole',ST_SetSRID(ST_MakePoint(2600000,1200000),2056),400,405)
RETURNING obj_id AS sid,wn_obj_id AS a \gset
INSERT INTO tww_app.vw_tww_wastewater_node
  (identifier,fk_wastewater_structure,situation3d_geometry,bottom_level)
VALUES ('R250_DIRECT_B',:'sid',ST_SetSRID(ST_MakePoint(2600001,1200001,401),2056),401)
RETURNING obj_id AS b \gset
SELECT set_config('research.sid', :'sid', false),
       set_config('research.a', :'a', false),
       set_config('research.b', :'b', false);
DELETE FROM tww_od.wastewater_networkelement WHERE obj_id=:'a';
SELECT pg_temp.assert_state(CASE current_setting('research.variant') WHEN 'C' THEN 'B' ELSE 'NULL' END,false);
\echo PASS expected direct-delete coverage comparison
ROLLBACK;

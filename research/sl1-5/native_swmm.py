"""Research-only native SWMM checks; run inside the official PUM container."""
import importlib.util
import json
import os
import pathlib
import traceback
from decimal import Decimal
import psycopg
from psycopg.rows import dict_row

ROOT = pathlib.Path("/pum")
VIEWS = ROOT / "datamodel/app/view/swmm_views"
OUT = ROOT / "sl-evidence"
OUT.mkdir(exist_ok=True)
conn = psycopg.connect("service=pg_tww", row_factory=dict_row)
def rows(sql, args=()):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall() if cur.description else []
def one(sql,args=()):
    result=rows(sql,args)
    if len(result)!=1:
        raise RuntimeError(f"expected one row, got {result!r}")
    return result[0]
def insert(table, fields, schema="tww_app"):
    from psycopg import sql
    query=sql.SQL("INSERT INTO {}.{} ({}) VALUES ({}) RETURNING obj_id").format(
        sql.Identifier(schema),sql.Identifier(table),
        sql.SQL(",").join(map(sql.Identifier,fields)),
        sql.SQL(",").join(sql.Placeholder() for _ in fields))
    return one(query,tuple(fields.values()))["obj_id"]
def code(table, vsacode):
    return one(f"SELECT code FROM tww_vl.{table} WHERE vsacode=%s",(vsacode,))["code"]
def node(name,x,z=410):
    geom=one("SELECT ST_SetSRID(ST_MakePoint(%s,1200000),2056) AS geom",(x,))["geom"]
    ws=insert("vw_tww_wastewater_structure",dict(identifier=name,ws_type="manhole",status=code("wastewater_structure_status",8493),situation3d_geometry=geom,wn_bottom_level=z))
    return one("SELECT wn_obj_id FROM tww_app.vw_tww_wastewater_structure WHERE obj_id=%s",(ws,))["wn_obj_id"]
def view_patch(file, pairs):
    text=(VIEWS/file).read_text()
    for old,new in pairs:
        if old not in text:
            raise RuntimeError("patch source mismatch: "+old)
        text=text.replace(old,new)
    rows(text)
def near(a,b):
    return a is not None and abs(float(a)-float(b))<1e-5
def pump():
    a=node("SL1 source",2600000)
    b=node("SL1 sink",2600010,409)
    pid=insert("vw_pump",dict(identifier="SL1 pump",fk_wastewater_node=a,fk_overflow_to=b,start_level=412.5,stop_level=411))
    control=insert("vw_pump",dict(identifier="SL1 null",fk_wastewater_node=b,fk_overflow_to=a))
    def get(pid):
        return one("SELECT * FROM tww_app.swmm_vw_pumps WHERE name=%s",(pid,))
    before=get(pid); null_before=get(control)
    view_patch("16_vw_swmm_pumps.sql",[("pu.start_level as StartupDepth","(pu.start_level - coalesce(wn.bottom_level,0)) as StartupDepth"),("pu.stop_level as ShutoffDepth","(pu.stop_level - coalesce(wn.bottom_level,0)) as ShutoffDepth")])
    after=get(pid); null_after=get(control)
    expected=lambda v: near(v["startupdepth"],2.5) and near(v["shutoffdepth"],1)
    return dict(baseline=before,candidate=after,expected=[2.5,1],red=not expected(before),green=expected(after),controls=null_before==null_after and all(before[k]==after[k] for k in before if k not in ("startupdepth","shutoffdepth")))
def catchment():
    a=node("SL catch sanitary",2600100)
    b=node("SL catch storm",2600110)
    c=insert("catchment_area",dict(identifier="SL catchment",surface_area=5,population_density_current=100,population_density_planned=150,fk_wastewater_networkelement_ww_current=a,fk_wastewater_networkelement_ww_planned=a,fk_wastewater_networkelement_rw_current=b),schema="tww_od")
    return a,b,c
def dwf():
    a,b,c=catchment()
    def get():
        return rows("SELECT node,state,baseline,hierarchy FROM tww_app.swmm_vw_dwf WHERE node IN (%s,%s) ORDER BY node,state",(a,b))
    before=get()
    pairs=[(f"WHEN fk_wastewater_networkelement_{s} is not null",f"WHEN type_ca = '{s}'") for s in ("ww_current","ww_planned","rw_current","rw_planned")]
    view_patch("11_vw_swmm_dwf.sql",pairs)
    after=get()
    def check(rr):
        d={(v["node"],v["state"]):v["baseline"] for v in rr}
        return len(rr)==3 and near(d.get((a,"current")),5*100*160/86400) and near(d.get((a,"planned")),5*150*160/86400) and near(d.get((b,"current")),0)
    return dict(baseline=before,candidate=after,red=not check(before),green=check(after),controls=[(v["node"],v["state"],v["hierarchy"]) for v in before]==[(v["node"],v["state"],v["hierarchy"]) for v in after])
def xsection():
    profile=insert("pipe_profile",dict(identifier="SL3 rectangle",profile_type=code("pipe_profile_profile_type",3353)),schema="tww_od")
    geom=one("SELECT ST_ForceCurve(ST_SetSRID(ST_MakeLine(ST_MakePoint(2600200,1200000,410),ST_MakePoint(2600210,1200000,409)),2056)) AS geom")["geom"]
    reach=insert("vw_tww_reach",dict(ws_identifier="SL3 reach",clear_height=1000,progression3d_geometry=geom))
    rows("UPDATE tww_od.reach SET fk_pipe_profile=%s WHERE obj_id=%s",(profile,reach))
    rows("UPDATE tww_od.wastewater_structure SET status=%s WHERE obj_id=(SELECT fk_wastewater_structure FROM tww_od.wastewater_networkelement WHERE obj_id=%s)",(code("wastewater_structure_status",8493),reach))
    def get():
        return one("SELECT * FROM tww_app.swmm_vw_xsections WHERE link=%s",(reach,))
    before=get()
    rows("UPDATE tww_od.pipe_profile SET height_width_ratio=2 WHERE obj_id=%s",(profile,))
    control_before=get()
    rows("UPDATE tww_od.pipe_profile SET height_width_ratio=NULL WHERE obj_id=%s",(profile,))
    view_patch("23_vw_swmm_xsections.sql",[("WHEN pp.height_width_ratio IS NULL THEN 0.002","WHEN pp.height_width_ratio IS NULL THEN coalesce(nullif(re.clear_height,0)/1000::float,0.1)"),("ELSE 0.002  --TODO","ELSE coalesce(nullif(re.clear_height,0)/1000::float,0.1)  --TODO")])
    after=get()
    rows("UPDATE tww_od.pipe_profile SET height_width_ratio=2 WHERE obj_id=%s",(profile,))
    control_after=get()
    expected=lambda v:near(v["geom1"],1) and near(v["geom2"],1)
    return dict(baseline=before,candidate=after,red=not expected(before),green=expected(after),controls=control_before==control_after and near(control_after["geom2"],0.5))
def export_instance():
    path=ROOT/"plugin/teksi_wastewater/processing_provider/TwwSwmm.py"
    spec=importlib.util.spec_from_file_location("real_tww_swmm",path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    swmm=module.TwwSwmm("SL research",None,"current",None,None,None,None,None)
    # Same transaction as the real fixtures. The production exporter only needs a standard tuple cursor.
    class ConnectionAdapter:
        def cursor(self):
            return conn.cursor(row_factory=psycopg.rows.tuple_row)
    swmm.con=ConnectionAdapter()
    return swmm
def subareas():
    a,b,c=catchment()
    swmm=export_instance()
    def get():
        raw=rows("SELECT subcatchment,state FROM tww_app.swmm_vw_subareas WHERE tag=%s ORDER BY subcatchment",(c,))
        exported=swmm.swmm_table("SUBAREAS",None,"current",[a,b])
        matched=[line for line in exported.splitlines() if not line.startswith((";","[")) and line.strip()]
        return raw,exported,matched
    before,txt_before,lines_before=get()
    (OUT/"SL4-baseline-subareas.inp").write_text(txt_before)
    view_patch("10_vw_swmm_subareas.sql",[("state as state,","CASE WHEN state IN ('rw_current','ww_current') THEN 'current' ELSE 'planned' END as state,")])
    after,txt_after,lines_after=get()
    (OUT/"SL4-candidate-subareas.inp").write_text(txt_after)
    sc=rows("SELECT name,state FROM tww_app.swmm_vw_subcatchments WHERE tag=%s ORDER BY name",(c,))
    return dict(baseline=before,candidate=after,baseline_export_count=len(lines_before),candidate_export_count=len(lines_after),red=len(before)>0 and len(lines_before)==0,green=len(lines_after)==2 and {(v["subcatchment"],v["state"]) for v in after}=={(v["name"],v["state"]) for v in sc},controls=[v["subcatchment"] for v in before]==[v["subcatchment"] for v in after])
def weir():
    a=node("SL5 upstream",2600300)
    b=node("SL5 downstream",2600310,409)
    w=insert("vw_prank_weir",dict(identifier="SL5 weir",fk_wastewater_node=a,fk_overflow_to=b,level_min=412,level_max=413,hydraulic_overflow_length=1))
    before=one("SELECT * FROM tww_app.swmm_vw_weirs WHERE name=%s",(w,))
    rows("UPDATE tww_od.wastewater_node SET backflow_level_current=412.5 WHERE obj_id=%s",(a,))
    populated=one("SELECT * FROM tww_app.swmm_vw_weirs WHERE name=%s",(w,))
    return dict(baseline=before,populated=populated,geometric_crest_candidate=2,decision="SOURCE_OBSERVED; design oracle unresolved; no patch")
result={}
print("ENVIRONMENT",rows("SELECT version(),postgis_full_version()"),flush=True)
conn.rollback()
for name,func in [("SL1",pump),("SL2",dwf),("SL3",xsection),("SL4",subareas),("SL5",weir)]:
    try:
        value=func()
        value["status"]="NATIVE_RED_GREEN_EXPLORATORY" if value.get("red") and value.get("green") and value.get("controls") else "REVIEW_REQUIRED"
    except Exception as e:
        value=dict(status="HARNESS_FAILURE_NOT_EXECUTED",error=str(e),trace=traceback.format_exc())
    finally:
        conn.rollback()
    result[name]=value
    print(name,json.dumps(value,default=str),flush=True)
(OUT/"native-results.json").write_text(json.dumps(result,default=str,indent=2))
conn.close()

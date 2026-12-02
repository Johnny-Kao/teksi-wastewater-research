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
    view_patch("16_vw_swmm_pumps.sql",[("pu.start_level as StartupDepth","(pu.start_level - coalesce(wn.bottom_level,0))::numeric(7,3) as StartupDepth"),("pu.stop_level as ShutoffDepth","(pu.stop_level - coalesce(wn.bottom_level,0))::numeric(7,3) as ShutoffDepth")])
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

# Engine isolation: use measured native view values in minimal SWMM models.
# These are L2 hydraulic tests, not a claim that full exported Aletsch .inp runs.
import subprocess
import sys
from importlib.metadata import version
engine = {}
try:
    subprocess.run([sys.executable,"-m","pip","install","--target","/tmp/sl-swmm-toolkit","swmm-toolkit"],check=True)
    sys.path.insert(0,"/tmp/sl-swmm-toolkit")
    from swmm.toolkit import solver, output
    from swmm.toolkit.shared_enum import Time, NodeAttribute, LinkAttribute, SubcatchAttribute
    from importlib.metadata import distributions
    engine["package_versions"]={d.metadata["Name"]:d.version for d in distributions(path=["/tmp/sl-swmm-toolkit"])}
    options = """[TITLE]
SL native export differential
[OPTIONS]
FLOW_UNITS LPS
INFILTRATION HORTON
FLOW_ROUTING DYNWAVE
LINK_OFFSETS DEPTH
START_DATE 01/01/2020
START_TIME 00:00:00
REPORT_START_DATE 01/01/2020
REPORT_START_TIME 00:00:00
END_DATE 01/01/2020
END_TIME 02:00:00
REPORT_STEP 00:00:10
WET_STEP 00:00:10
DRY_STEP 00:00:10
ROUTING_STEP 00:00:01
[REPORT]
INPUT NO
CONTROLS NO
SUBCATCHMENTS ALL
NODES ALL
LINKS ALL
"""
    def run_engine(name,body,kind):
        inp=OUT/(name+".inp"); rpt=OUT/(name+".rpt"); binary=OUT/(name+".out")
        inp.write_text(options+body)
        try:
            solver.swmm_run(str(inp),str(rpt),str(binary))
        except Exception as exc:
            return {"status":"ENGINE_REJECTED_OR_FAILED","error":str(exc),"report":rpt.read_text(errors="replace")[-3500:] if rpt.exists() else ""}
        handle=output.init()
        try:
            output.open(handle,str(binary))
            n=output.get_times(handle,Time.NUM_PERIODS)
            step=output.get_times(handle,Time.REPORT_STEP)
            def metrics(series):
                return dict(maximum=max(series),sampled_volume_m3=sum(series)*step/1000,periods=len(series))
            if kind=="rain":
                return dict(status="SOLVED",runoff=metrics(output.get_subcatch_series(handle,0,SubcatchAttribute.RUNOFF_RATE,0,n-1)))
            return dict(status="SOLVED",flow=metrics(output.get_link_series(handle,0,LinkAttribute.FLOW_RATE,0,n-1)),max_depth=max(output.get_node_series(handle,0,NodeAttribute.INVERT_DEPTH,0,n-1)),flood=metrics(output.get_node_series(handle,0,NodeAttribute.FLOODING_LOSSES,0,n-1)))
        finally:
            output.close(handle)
    def pump_body(v):
        return f"""[STORAGE]
A 410 4 0 FUNCTIONAL 0 0 1 0 0
[OUTFALLS]
B 409 FREE NO
[PUMPS]
P A B C {v['status']} {v['startupdepth']} {v['shutoffdepth']}
[CURVES]
C PUMP2 0 0
C 0.1 5
C 4 5
[DWF]
A FLOW 2
"""
    def conduit_body(v):
        return f"""[JUNCTIONS]
A 410 2 0 0 0
[OUTFALLS]
B 409 FREE NO
[CONDUITS]
C A B 100 0.013 0 0 0 0
[XSECTIONS]
C {v['shape']} {v['geom1']} {v['geom2']} 0 0 1
[DWF]
A FLOW 100
"""
    def rain_body(has_subarea):
        # Preserve the real exporter parameters; only rename the object and omit the metadata tail.
        lines=(OUT/"SL4-candidate-subareas.inp").read_text().splitlines()
        data=next(line for line in lines if line.strip() and not line.startswith((";","[")))
        values=data.split("\\t") if "\\t" in data else data.split("\t")
        subarea="S "+ " ".join(values[1:7]) if has_subarea else ""
        return f"""[RAINGAGES]
G INTENSITY 0:05 1.0 TIMESERIES R
[SUBCATCHMENTS]
S G A 1 80 100 1 0
[SUBAREAS]
{subarea}
[INFILTRATION]
S 75 5 4 7 0
[TIMESERIES]
R 01/01/2020 00:00 0
R 01/01/2020 00:05 30
R 01/01/2020 00:30 30
R 01/01/2020 00:35 0
R 01/01/2020 02:00 0
[JUNCTIONS]
A 410 5 0 0 0
[OUTFALLS]
B 409 FREE NO
[CONDUITS]
C A B 100 0.013 0 0 0 0
[XSECTIONS]
C CIRCULAR 1 0 0 0 1
"""
    for cid,body,kind in [("SL1",pump_body,"hydraulic"),("SL3",conduit_body,"hydraulic"),("SL4",None,"rain")]:
        try:
            if not result[cid].get("green"):
                engine[cid]={"status":"NOT_EXECUTED_NATIVE_GATE"}
                continue
            if cid=="SL4":
                model_a,model_b=rain_body(False),rain_body(True)
            else:
                model_a,model_b=body(result[cid]["baseline"]),body(result[cid]["candidate"])
            engine[cid]={"baseline":run_engine(cid+"-baseline",model_a,kind),"candidate":run_engine(cid+"-candidate",model_b,kind)}
        except Exception:
            engine[cid]={"status":"HARNESS_FAILURE","trace":traceback.format_exc()}
except Exception:
    engine["setup"]={"status":"ENVIRONMENT_OR_HARNESS_FAILURE","trace":traceback.format_exc()}
print("ENGINE_RESULTS",json.dumps(engine,default=str),flush=True)
(OUT/"engine-results.json").write_text(json.dumps(engine,default=str,indent=2))

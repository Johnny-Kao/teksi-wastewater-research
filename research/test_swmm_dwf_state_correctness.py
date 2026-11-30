"""Characterize DWF routing against official PUM views and actual exporter.

No changes to production source. Positive controls and negative observations
are reported independently. No claim about final EPA solver output yet.
"""
import ast
import os
import sys
from pathlib import Path
import psycopg

UPSTREAM = Path(__file__).resolve().parents[1] / "upstream"
sys.path.insert(0, str(UPSTREAM))
from datamodel.test.test_network import TestNetwork


def exporter(conn):
    source = UPSTREAM / "plugin/teksi_wastewater/processing_provider/TwwSwmm.py"
    tree = ast.parse(source.read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "TwwSwmm")
    wanted = {"get_swmm_table", "swmm_table", "feedback_push"}
    methods = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    assert {n.name for n in methods} == wanted
    wrapper = ast.ClassDef(name="Exporter", bases=[], keywords=[], body=methods, decorator_list=[])
    ns = {"psycopg": psycopg}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[wrapper], type_ignores=[])), str(source), "exec"), ns)
    instance = ns["Exporter"]()
    instance.con = conn
    instance.feedback = None
    return instance


def main():
    t = TestNetwork()
    with psycopg.connect(os.environ["TEKSI_DB_DSN"]) as conn:
        t.__class__.conn = conn
        ex = exporter(conn)
        try:
            for case, current, planned, density, modes in [
                ("rain_only", 2, 8, None, ["rw_current", "rw_planned"]),
                ("waste_only", 2, 8, None, ["ww_current", "ww_planned"]),
                ("mixed_explicit", 2, 8, None, ["rw_current", "rw_planned", "ww_current", "ww_planned"]),
                ("mixed_density", None, None, (100, 200), ["rw_current", "rw_planned", "ww_current", "ww_planned"]),
            ]:
                nodes = {mode: t.make_manhole("dwf_" + case + "_" + mode, 2600000 + i*10, 1200000)[1]
                         for i, mode in enumerate(modes)}
                row = {"identifier": "dwf_" + case, "surface_area": 1,
                       "waste_water_production_current": current,
                       "waste_water_production_planned": planned,
                       **{"fk_wastewater_networkelement_" + mode: node for mode,node in nodes.items()}}
                if density:
                    row.update(population_density_current=density[0], population_density_planned=density[1])
                t.insert("vw_tww_catchment_area", row)
                expected = {}
                for mode, node in nodes.items():
                    state = mode.split("_")[1]
                    value = 0 if mode.startswith("rw") else (
                        (current if state == "current" else planned) if density is None
                        else density[0 if state == "current" else 1] * 160 / 86400)
                    expected[(node,state)] = value
                with conn.cursor() as cur:
                    cur.execute("SELECT node,state,baseline FROM tww_app.swmm_vw_dwf WHERE node = ANY(%s)", (list(nodes.values()),))
                    rows = cur.fetchall()
                actual = {(node,state): float(value) for node,state,value in rows}
                assert len(rows) == len(expected) and set(actual) == set(expected)
                mismatches = [(mode, expected[(node, mode.split("_")[1])], actual[(node, mode.split("_")[1])])
                              for mode,node in nodes.items()
                              if abs(expected[(node,mode.split("_")[1])] - actual[(node,mode.split("_")[1])]) > 1e-6]
                print(case, "mismatches", mismatches, flush=True)
                for state in ("current","planned"):
                    section = ex.swmm_table("DWF", None, state, list(nodes.values()))
                    print(case, state, "actual exported DWF:\n" + section, flush=True)
                    assert "[DWF]" in section
                    for node in nodes.values():
                        if state == "planned" or any(n == node and s == "current" for n,s in expected):
                            assert node in section
                if case == "rain_only":
                    assert not mismatches
                else:
                    assert mismatches, "candidate not reproduced"
                conn.rollback()
        finally:
            conn.rollback()


if __name__ == "__main__":
    main()

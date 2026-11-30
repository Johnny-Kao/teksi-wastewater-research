"""NET-2: run exact upstream graph methods on graph fixtures and official PUM views.

Research characterization, not an upstream regression test or patch.
A missing special_structure connector is NOT a missing physical pipe.
"""
import ast
import copyreg
import os
import sys
from pathlib import Path

import networkx as nx

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = Path(os.environ.get("TEKSI_UPSTREAM", ROOT / "upstream"))
SOURCE = UPSTREAM / "plugin/teksi_wastewater/tools/twwnetwork.py"


class Point:
    pass


def original_class():
    tree = ast.parse(SOURCE.read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef)
               and n.name == "TwwGraphManager")
    wanted = {"_addEdges", "getTree"}
    methods = [n for n in cls.body if isinstance(n, ast.FunctionDef)
               and n.name in wanted]
    assert {n.name for n in methods} == wanted
    wrapper = ast.ClassDef(name="Original", bases=[], keywords=[],
                           body=methods, decorator_list=[])
    ns = {"nx": nx, "copyreg": copyreg, "QgsPointXY": Point}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[wrapper],
                 type_ignores=[])), str(SOURCE), "exec"), ns)
    return ns["Original"]


class Feature(dict):
    def id(self):
        return self["gid"]


class Provider:
    def __init__(self, rows):
        self.rows = rows

    def getFeatures(self):
        return iter(self.rows)


class Layer:
    def __init__(self, rows):
        self.rows = rows

    def dataProvider(self):
        return Provider(self.rows)


def graph_from_rows(nodes, segments):
    original = original_class()()
    original.graph = nx.DiGraph()
    original.dirty = False
    original._profile = lambda _: None
    original.vertexIds = {n["obj_id"]: n["gid"] for n in nodes}
    for n in nodes:
        original.graph.add_node(n["gid"], objId=n["obj_id"],
                                objType=n.get("type", "wastewater_node"))
    original.edge_layer = Layer([Feature(s) for s in segments])
    original._addEdges()
    assert original.graph.number_of_edges() == len(segments), "graph edge loss at construction"
    return original


def assess(original, start, upstream=False):
    g = original.graph.reverse(copy=False) if upstream else original.graph
    origin = original.vertexIds[start]
    # Independent reachability oracle: traversal of every outgoing edge,
    # not the predecessor tree of a shortest-path algorithm.
    reached = {origin}
    pending = [origin]
    expected = {}
    while pending:
        u = pending.pop()
        for v, data in g[u].items():
            expected[data["feature"]] = data
            if v not in reached:
                reached.add(v)
                pending.append(v)
    nodes, edges = original.getTree(origin, upstream)
    got = {data["feature"]: data for _, _, data in edges}
    assert {node["objId"] for node in nodes} == {g.nodes[n]["objId"] for n in reached}
    assert got.keys() <= expected.keys()
    missing = [expected[i] for i in sorted(expected.keys() - got.keys())]
    expected_reaches = {d["baseFeature"] for d in expected.values() if d["objType"] == "reach"}
    got_reaches = {d["baseFeature"] for d in got.values() if d["objType"] == "reach"}
    result = {
        "expected_edges": len(expected), "actual_edges": len(got),
        "missing_physical_segments": [d["baseFeature"] for d in missing if d["objType"] == "reach"],
        "missing_connectors": [d["feature"] for d in missing if d["objType"] != "reach"],
        "missing_whole_reaches": sorted(expected_reaches - got_reaches),
    }
    print(start, "upstream" if upstream else "downstream", result, flush=True)
    return result


def model_fixture(edges):
    names = sorted({n for a, b, *_ in edges for n in (a, b)})
    nodes = [{"gid": i + 1, "obj_id": n} for i, n in enumerate(names)]
    segments = [{"gid": i + 1, "obj_id": name, "type": typ,
                 "from_obj_id": a, "to_obj_id": b, "length_calc": length}
                for i, (a, b, name, typ, length) in enumerate(edges)]
    return graph_from_rows(nodes, segments)


def graph_controls():
    r, c = "reach", "special_structure"
    linear = model_fixture([("A", "B", "a", r, 1), ("B", "C", "b", r, 2)])
    assert assess(linear, "A")["expected_edges"] == assess(linear, "A")["actual_edges"]
    diamond = model_fixture([("A", "B", "ab", r, 1), ("B", "D", "bd", r, 1),
                             ("A", "C", "ac", r, 3), ("C", "D", "cd", r, 3)])
    assert assess(diamond, "A")["missing_whole_reaches"] == ["cd"]
    # SQL uses separate reach-point vertices and structure connector edges.
    expanded = model_fixture([
        ("A", "a1", "A", c, 0), ("a1", "b1", "ab", r, 1),
        ("b1", "B", "B", c, 0), ("B", "b2", "B", c, 0),
        ("b2", "d1", "bd", r, 1), ("d1", "D", "D", c, 0),
        ("A", "a2", "A", c, 0), ("a2", "c1", "ac", r, 3),
        ("c1", "C", "C", c, 0), ("C", "c2", "C", c, 0),
        ("c2", "d2", "cd", r, 3), ("d2", "D", "D", c, 0),
    ])
    for start, reverse in [("A", False), ("D", True)]:
        result = assess(expanded, start, reverse)
        assert not result["missing_physical_segments"]
        assert len(result["missing_connectors"]) == 1
    # A shorter bypass can join at a blind node inside a long physical reach.
    blind = model_fixture([
        ("A", "a1", "A", c, 0), ("a1", "X", "main", r, 50),
        ("X", "end", "main", r, 10), ("A", "a2", "A", c, 0),
        ("a2", "bend", "bypass", r, 10), ("bend", "X", "", c, 0),
    ])
    result = assess(blind, "A")
    assert result["missing_physical_segments"] == ["main"]
    assert not result["missing_whole_reaches"]


def official_model():
    import psycopg
    from psycopg.rows import dict_row
    sys.path.insert(0, str(UPSTREAM))
    from datamodel.test.test_network import TestNetwork

    # Use upstream helpers and generated views; all changes rollback.
    t = TestNetwork()
    with psycopg.connect(os.environ["TEKSI_DB_DSN"]) as conn:
        t.__class__.conn = conn
        try:
            def node(name, x, y):
                return t.make_manhole(name, x, y)[1]

            def reach(name, a, b, from_node, to_node):
                oid, _, _ = t.make_reach(name, *a, *b)
                t.connect_reach(oid, from_id=from_node, to_id=to_node)
                return oid

            def read_graph():
                t.refresh_graph()
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute("SELECT gid,obj_id,type FROM tww_app.vw_network_node")
                    nodes = cur.fetchall()
                    cur.execute("SELECT gid,obj_id,type,from_obj_id,to_obj_id,length_calc "
                                "FROM tww_app.vw_network_segment")
                    segments = cur.fetchall()
                return graph_from_rows(nodes, segments)

            a, b, c, d = [node("net2_" + name, x, y) for name, x, y in
                          [("A", 2600000, 1200000), ("B", 2600010, 1200005),
                           ("C", 2600010, 1199980), ("D", 2600020, 1200000)]]
            ids = [reach("net2_AB", (2600000,1200000), (2600010,1200005), a,b),
                   reach("net2_BD", (2600010,1200005), (2600020,1200000), b,d),
                   reach("net2_AC", (2600000,1200000), (2600010,1199980), a,c),
                   reach("net2_CD", (2600010,1199980), (2600020,1200000), c,d)]
            original = read_graph()
            assert set(ids) <= {data["baseFeature"] for _,_,data in original.graph.edges(data=True)}
            for start, reverse in [(a,False),(d,True)]:
                result = assess(original, start, reverse)
                assert result["expected_edges"] >= 12
                assert result["actual_edges"] < result["expected_edges"]
                # Characterize rather than assume physical pipes disappear.
            conn.rollback()

            a = node("net2_blind_A",2600000,1200000)
            d = node("net2_blind_D",2600020,1200000)
            main = reach("net2_main",(2600000,1200000),(2600020,1200000),a,d)
            curve = t.geom_from_text("LINESTRING Z (2600000 1200000 100,"
                "2600000 1200020 100,2600010 1200020 100,"
                "2600010 1200000 100,2600020 1200000 100)")
            # Same upstream view as ordinary reach editing; preserve distinct endpoints.
            curve = t.execute("ST_ForceCurve(%s::geometry)", [curve])
            t.update("vw_tww_reach", {"progression3d_geometry": curve}, main)
            bypass = reach("net2_bypass",(2600000,1200000),(2600010,1200000),a,main)
            original = read_graph()
            print("main",main,"bypass",bypass,flush=True)
            result = assess(original,a)
            assert result["expected_edges"] > 0
            # Do not promote until actual missing physical segment or whole reach shown.
            print("PUM blind-junction characterization:",result,flush=True)
        finally:
            conn.rollback()


if __name__ == "__main__":
    graph_controls()
    if os.environ.get("TEKSI_DB_DSN"):
        official_model()

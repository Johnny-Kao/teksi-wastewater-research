"""Native research acceptance: topology edits, repeated refresh and scaled timing."""

import importlib.util
import os
import resource
import statistics
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
)
from qgis.gui import QgsMapCanvas
from teksi_wastewater.tools.twwmaptools import TwwTreeMapTool
from teksi_wastewater.tools.twwnetwork import TwwGraphManager
from teksi_wastewater.utils.database_utils import DatabaseUtils

from .test_topology_refresh_974 import _layer, _snap, reach


def _query(sql, params=()):
    with DatabaseUtils.PsycopgConnection() as conn:
        cur = conn.cursor()
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else []


@pytest.fixture
def network(reach):
    app, reach_id, from_id, to_id = reach
    node = _layer("vw_network_node", "situation_geometry", "Point")
    edge = _layer("vw_network_segment", "progression_geometry", "CompoundCurve")
    project = QgsProject.instance()
    project.addMapLayer(node, False)
    project.addMapLayer(edge, False)
    canvas = QgsMapCanvas()
    canvas.resize(800, 600)
    canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:2056"))
    canvas.setLayers([node, edge])
    canvas.setExtent(QgsRectangle(2599950, 1199950, 2600180, 1200080))
    canvas.show()
    app.processEvents()
    manager = TwwGraphManager()
    manager.setLayers(edge, node)
    iface = SimpleNamespace(mapCanvas=lambda: canvas, messageBar=lambda: None)
    tools = [TwwTreeMapTool(iface, None, manager) for _ in range(2)]
    try:
        yield app, manager, node, edge, tools, reach_id, from_id, to_id
    finally:
        for tool in tools:
            tool.snapper = None
            tool.deleteLater()
        canvas.setLayers([])
        canvas.close()
        canvas.deleteLater()
        app.processEvents()
        project.removeMapLayer(node.id())
        project.removeMapLayer(edge.id())


def _assert_consistent(manager, node, edge):
    database_nodes = dict(_query("SELECT obj_id, gid FROM tww_app.vw_network_node"))
    database_edges = {
        (a, b): gid for a, b, gid in _query(
            "SELECT from_obj_id, to_obj_id, gid FROM tww_app.vw_network_segment"
        )
    }
    assert {f["obj_id"]: f.id() for f in node.getFeatures()} == database_nodes
    assert {f.id() for f in edge.getFeatures()} == set(database_edges.values())
    assert manager.vertexIds == database_nodes
    assert set(manager.graph.nodes) == set(database_nodes.values())
    assert {
        (manager.graph.nodes[a]["objId"], manager.graph.nodes[b]["objId"]): data["feature"]
        for a, b, data in manager.graph.edges(data=True)
    } == database_edges
    return database_nodes


def _trace(manager, tool, point, start, expected, upstream):
    match = _snap(tool, point)
    assert match.isValid(), (point, start)
    assert match.featureId() == manager.vertexIds[start]
    nodes, edges = manager.getTree(match.featureId(), upstream)
    assert {n["objId"] for n in nodes} == set(expected)
    assert len(edges) == len(expected) - 1
    return edges


@pytest.mark.qgis
def test_refresh_after_add_move_delete_and_repeated_refresh(network):
    app, manager, node, edge, tools, reach_id, from_id, to_id = network
    start = QgsPointXY(2600000, 1200000)
    end = QgsPointXY(2600100, 1200000)
    old_mh = QgsPointXY(2600130, 1200000)
    new_mh = QgsPointXY(2600130, 1200030)
    moved_end = QgsPointXY(2600100, 1200030)
    messages = []
    manager.message_emitted.connect(lambda *args: messages.append(args))

    def refresh():
        messages.clear()
        manager.refresh()
        app.processEvents()
        assert len(messages) == 2 and all(m[0] == "Success" for m in messages), messages
        return _assert_consistent(manager, node, edge)

    def check_base(endpoint):
        _trace(manager, tools[0], start, from_id, {from_id, to_id}, False)
        _trace(manager, tools[1], endpoint, to_id, {from_id, to_id}, True)

    _assert_consistent(manager, node, edge)
    check_base(end)
    mh_id = None
    try:
        mh_id = _query(
            """INSERT INTO tww_app.vw_tww_wastewater_structure
            (identifier, situation3d_geometry) VALUES ('research-974-manhole',
            ST_SetSRID(ST_MakePoint(2600130, 1200000), 2056)) RETURNING obj_id"""
        )[0][0]
        wn_id = _query(
            "SELECT wn_obj_id FROM tww_app.vw_tww_wastewater_structure WHERE obj_id = %s",
            (mh_id,),
        )[0][0]
        assert wn_id
        _query(
            "UPDATE tww_app.vw_tww_reach SET rp_to_fk_wastewater_networkelement = %s WHERE obj_id = %s",
            (wn_id, reach_id),
        )
        ids = refresh()
        assert set(ids) == {from_id, to_id, wn_id}
        expected = {from_id, to_id, wn_id}
        _trace(manager, tools[0], start, from_id, expected, False)
        _trace(manager, tools[1], old_mh, wn_id, expected, True)

        _query(
            """UPDATE tww_app.vw_tww_wastewater_structure SET situation3d_geometry =
            ST_SetSRID(ST_MakePoint(2600130, 1200030), 2056) WHERE obj_id = %s""",
            (mh_id,),
        )
        ids = refresh()
        assert manager.graph.nodes[ids[wn_id]]["point"].distance(new_mh) < 0.01
        # Moving a structure also translates the connected reach point and reach.
        assert manager.graph.nodes[ids[to_id]]["point"].distance(moved_end) < 0.01
        assert not _snap(tools[1], end).isValid()
        assert not _snap(tools[1], old_mh).isValid()
        _trace(manager, tools[0], start, from_id, expected, False)
        _trace(manager, tools[1], new_mh, wn_id, expected, True)

        _query(
            "UPDATE tww_app.vw_tww_reach SET rp_to_fk_wastewater_networkelement = NULL WHERE obj_id = %s",
            (reach_id,),
        )
        _query("DELETE FROM tww_app.vw_tww_wastewater_structure WHERE obj_id = %s", (mh_id,))
        mh_id = None
        ids = refresh()
        assert set(ids) == {from_id, to_id}
        assert not _snap(tools[1], new_mh).isValid()
        assert not _snap(tools[1], end).isValid()
        # Disconnecting/deleting the manhole does not undo the geometry edit.
        assert manager.graph.nodes[ids[to_id]]["point"].distance(moved_end) < 0.01
        check_base(moved_end)

        for _ in range(5):
            previous = ids
            ids = refresh()
            assert set(previous.values()).isdisjoint(ids.values())
            check_base(moved_end)
    finally:
        if mh_id is not None:
            _query(
                "UPDATE tww_app.vw_tww_reach SET rp_to_fk_wastewater_networkelement = NULL WHERE obj_id = %s",
                (reach_id,),
            )
            _query("DELETE FROM tww_app.vw_tww_wastewater_structure WHERE obj_id = %s", (mh_id,))


@pytest.mark.qgis
@pytest.mark.skipif(not os.getenv("TWW_974_BENCHMARK"), reason="research benchmark only")
def test_scaled_refresh_benchmark(network):
    app, manager, node, edge, tools, reach_id, from_id, to_id = network
    mode = os.environ["TWW_974_BENCHMARK"]
    assert mode in ("baseline", "fixed")
    refresh = TwwGraphManager.refresh
    if mode == "baseline":
        spec = importlib.util.spec_from_file_location(
            "teksi_wastewater.tools._research_baseline",
            Path(__file__).with_name("_topology_baseline.py"),
        )
        baseline = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(baseline)
        refresh = baseline.TwwGraphManager.refresh

    count = 2000
    _query(
        """INSERT INTO tww_app.vw_tww_reach (identifier, progression3d_geometry)
        SELECT 'research-974-scale-' || i,
          ST_ForceCurve(ST_SetSRID(ST_MakeLine(
            ST_MakePoint(2601000 + mod(i, 50) * 30, 1201000 + (i / 50) * 30, 100),
            ST_MakePoint(2601010 + mod(i, 50) * 30, 1201000 + (i / 50) * 30, 100)
          ), 2056))
        FROM generate_series(1, %s) AS i""",
        (count,),
    )
    try:
        manager.refresh()
        app.processEvents()
        assert manager.graph.number_of_nodes() == (count + 1) * 2
        assert manager.graph.number_of_edges() == count + 1
        # Include the whole synthetic network in the canvas extent.
        canvas = tools[0].canvas
        canvas.setExtent(QgsRectangle(2599950, 1199950, 2602550, 1202250))
        app.processEvents()
        point = QgsPointXY(2600000, 1200000)
        refresh_ms, cpu_ms, lookup_ms = [], [], []
        correct = []
        for sample in range(6):
            # Start each sample with a genuinely warm locator at the current generation.
            tools[0].snapper = None
            match = _snap(tools[0], point)
            assert match.isValid() and match.featureId() == manager.vertexIds[from_id]
            start_wall, start_cpu = time.perf_counter(), time.process_time()
            refresh(manager)
            app.processEvents()
            wall = (time.perf_counter() - start_wall) * 1000
            cpu = (time.process_time() - start_cpu) * 1000
            start_lookup = time.perf_counter()
            match = _snap(tools[0], point)
            lookup = (time.perf_counter() - start_lookup) * 1000
            ok = match.isValid() and match.featureId() == manager.vertexIds[from_id]
            if mode == "fixed":
                assert ok
                _trace(manager, tools[0], point, from_id, {from_id, to_id}, False)
            assert manager.graph.number_of_nodes() == (count + 1) * 2
            assert manager.graph.number_of_edges() == count + 1
            if sample > 0:
                refresh_ms.append(wall)
                cpu_ms.append(cpu)
                lookup_ms.append(lookup)
                correct.append(bool(ok))
        print(
            f"BENCHMARK mode={mode} reaches={count + 1} nodes={(count + 1) * 2} "
            f"refresh_ms={statistics.median(refresh_ms):.2f} "
            f"cpu_ms={statistics.median(cpu_ms):.2f} "
            f"first_lookup_ms={statistics.median(lookup_ms):.2f} "
            f"max_rss_kib={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss} "
            f"correct={sum(correct)}/{len(correct)} samples_ms={refresh_ms}",
            flush=True,
        )
        if mode == "baseline":
            assert not any(correct), correct
    finally:
        _query("DELETE FROM tww_app.vw_tww_reach WHERE identifier LIKE %s", ("research-974-scale-%",))
        DatabaseUtils.refresh_network_simple()

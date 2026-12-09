"""Independent recheck of the historical #373 SQL-button reports.

Use native editable PostgreSQL layers and the production toolbar callback.
No production changes; each test starts with a fresh reach.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from qgis.core import QgsApplication, QgsGeometry, QgsProject, QgsVectorLayer
from qgis.PyQt.QtWidgets import QAction

from .test_topology_refresh_974 import reach  # noqa: F401
from .test_topology_refresh_974_acceptance import network, _query  # noqa: F401


@pytest.fixture
def editing(network):
    app, manager, node, edge, tools, reach_id, from_id, to_id = network
    path = str(Path(QgsApplication.pkgDataPath()) / "python" / "plugins")
    if path not in sys.path:
        sys.path.insert(0, path)
    from teksi_wastewater.teksi_wastewater_plugin import TeksiWastewaterPlugin

    layer = QgsVectorLayer(
        "service='pg_tww' key='obj_id' estimatedmetadata=true "
        'table="tww_app"."vw_tww_reach" (progression3d_geometry)',
        "vw_tww_reach", "postgres",
    )
    assert layer.isValid(), layer.error().message()
    project = QgsProject.instance()
    project.addMapLayer(layer, False)
    node.setReadOnly(True)
    edge.setReadOnly(True)
    messages = []
    warnings = []
    manager.message_emitted.connect(lambda *args: messages.append(args))
    plugin = SimpleNamespace(
        network_analyzer=manager,
        iface=SimpleNamespace(messageBar=lambda: SimpleNamespace(
            pushMessage=lambda *args, **kwargs: warnings.append((args, kwargs))
        )),
    )
    plugin._check_layers_in_edit_mode = (
        lambda: TeksiWastewaterPlugin._check_layers_in_edit_mode(plugin)
    )
    action = QAction("SQL")
    action.triggered.connect(
        lambda: TeksiWastewaterPlugin.refreshNetworkTopologyActionClicked(plugin)
    )

    def refresh():
        messages.clear()
        warnings.clear()
        action.trigger()
        app.processEvents()
        assert not warnings, warnings
        assert len(messages) == 2 and all(m[0] == "Success" for m in messages), messages

    def feature():
        return next(f for f in layer.getFeatures() if f["obj_id"] == reach_id)

    try:
        yield layer, feature, refresh, manager, node, edge, reach_id, from_id, to_id
    finally:
        if layer.isEditable():
            layer.rollBack()
        project.removeMapLayer(layer.id())


def _edit_geometry(layer, feature, coordinates):
    geometry = QgsGeometry.fromWkt("CompoundCurve Z ((" + coordinates + "))")
    assert not geometry.isNull()
    assert layer.startEditing()
    assert layer.changeGeometry(feature().id(), geometry)
    assert layer.commitChanges(), layer.commitErrors()


def _segment_state(reach_id):
    return _query(
        """SELECT COUNT(s.gid),
               COALESCE(BOOL_AND(ST_Equals(
                   ST_Force2D(ST_CurveToLine(s.progression_geometry)),
                   ST_Force2D(ST_CurveToLine(r.progression3d_geometry))
               )), false)
           FROM tww_od.reach r
           LEFT JOIN tww_app.vw_network_segment s
             ON s.obj_id = r.obj_id AND s.type = 'reach'
           WHERE r.obj_id = %s""",
        (reach_id,),
    )[0]


def _channel_state(reach_id):
    return _query(
        """SELECT COUNT(c.obj_id),
                  COALESCE(BOOL_AND(ST_Equals(
                    ST_Force2D(ST_CurveToLine(c.progression2d_geometry)),
                    ST_Force2D(ST_CurveToLine(r.progression3d_geometry))
                  )), false)
           FROM tww_od.reach r
           JOIN tww_od.wastewater_networkelement ne ON ne.obj_id = r.obj_id
           LEFT JOIN tww_app.mvw_tww_channel c ON c.obj_id = ne.fk_wastewater_structure
           WHERE r.obj_id = %s""",
        (reach_id,),
    )[0]


def _assert_geometry(layer, feature, edge, reach_id):
    db = _segment_state(reach_id)
    assert db == (1, True), ("segment DB geometry", db)
    # Channel maintenance view has its own refresh action. Report its state
    # separately; the original topology/segment assertions must run to completion.
    print("channel DB geometry (separate view)", _channel_state(reach_id), flush=True)
    matches = [f for f in edge.getFeatures() if f["obj_id"] == reach_id]
    assert len(matches) == 1, ("segment provider count", len(matches))
    reach_geometry = feature().geometry()
    segment_geometry = matches[0].geometry()
    assert segment_geometry.length() == pytest.approx(reach_geometry.length(), abs=0.01)
    assert segment_geometry.hausdorffDistance(reach_geometry) < 0.01


@pytest.mark.qgis
def test_saved_topology_survives_empty_edit_session(editing):
    """Original 2024 report: save move, enter edit mode again, SQL, exit."""
    layer, feature, refresh, manager, node, edge, reach_id, _, _ = editing
    _query("REFRESH MATERIALIZED VIEW tww_app.mvw_tww_channel")
    assert _channel_state(reach_id) == (1, True)
    _edit_geometry(
        layer, feature,
        "2600000 1200020 100, 2600100 1200040 100",
    )
    assert layer.startEditing()
    assert not layer.isModified()
    refresh()
    _assert_geometry(layer, feature, edge, reach_id)
    assert not layer.isModified()
    assert layer.rollBack()
    _assert_geometry(layer, feature, edge, reach_id)
    # Check again after another independent refresh (not just the canvas).
    refresh()
    _assert_geometry(layer, feature, edge, reach_id)


@pytest.mark.qgis
def test_adding_first_and_second_interior_vertices_keeps_segments(editing):
    """2026 report: moving one vertex works; adding another empties the view."""
    layer, feature, refresh, manager, node, edge, reach_id, _, _ = editing
    _query("REFRESH MATERIALIZED VIEW tww_app.mvw_tww_channel")
    assert _channel_state(reach_id) == (1, True)
    for coordinates in (
        "2600000 1200000 100, 2600050 1200010 100, 2600100 1200000 100",
        "2600000 1200000 100, 2600050 1200020 100, 2600100 1200000 100",
        "2600000 1200000 100, 2600030 1200010 100, 2600070 1200020 100, 2600100 1200000 100",
    ):
        _edit_geometry(layer, feature, coordinates)
        assert _query(
            "SELECT ST_NPoints(ST_CurveToLine(progression3d_geometry)) "
            "FROM tww_od.reach WHERE obj_id = %s", (reach_id,),
        )[0][0] == coordinates.count(",") + 1
        refresh()
        _assert_geometry(layer, feature, edge, reach_id)


@pytest.mark.qgis
def test_delete_reach_then_sql_clears_views_without_deleted_layer_error(editing):
    """2026 report: delete edited reach, SQL, no restart or stale segments."""
    layer, feature, refresh, manager, node, edge, reach_id, from_id, to_id = editing
    channel_id = _query(
        "SELECT fk_wastewater_structure FROM tww_od.wastewater_networkelement "
        "WHERE obj_id = %s", (reach_id,),
    )[0][0]
    _edit_geometry(
        layer, feature,
        "2600000 1200000 100, 2600050 1200010 100, 2600100 1200000 100",
    )
    refresh()
    assert _segment_state(reach_id) == (1, True)
    assert layer.startEditing()
    assert layer.deleteFeature(feature().id())
    assert layer.commitChanges(), layer.commitErrors()
    refresh()
    assert not _query("SELECT 1 FROM tww_app.vw_tww_reach WHERE obj_id = %s", (reach_id,))
    assert not _query("SELECT 1 FROM tww_app.vw_network_segment WHERE obj_id = %s", (reach_id,))
    print("channel DB rows after deletion (separate view)", _query(
        "SELECT COUNT(*) FROM tww_app.mvw_tww_channel WHERE obj_id = %s", (channel_id,),
    ), flush=True)
    assert not any(f["obj_id"] == reach_id for f in edge.getFeatures())
    assert not any(f["obj_id"] in (from_id, to_id) for f in node.getFeatures())
    assert not any(d["baseFeature"] == reach_id for _, _, d in manager.graph.edges(data=True))
    assert node.isValid() and edge.isValid()
    refresh()

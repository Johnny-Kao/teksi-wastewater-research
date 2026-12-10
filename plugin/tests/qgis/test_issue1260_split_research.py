"""Native split baseline in an isolated disposable PostGIS database."""
from pathlib import Path
import math

import pytest
from qgis.core import (
    Qgis, QgsPointXY, QgsProject, QgsVectorLayer, QgsApplication,
)
from qgis.testing import start_app
from teksi_wastewater.interlis.interlis_importer_exporter import InterlisImporterExporter
from teksi_wastewater.utils.database_utils import DatabaseUtils

ROOT = Path("/usr/src")
MODES = [
    Qgis.TransactionMode.Disabled,
    Qgis.TransactionMode.AutomaticGroups,
    Qgis.TransactionMode.BufferedGroups,
]
DATA = ROOT / "plugin/tests/qgis/data"
PROJECT = ROOT / "project/teksi_wastewater.qgs"


@pytest.fixture(scope="session")
def qgis_app():
    app = start_app()
    config = DatabaseUtils.databaseConfig
    config.PGHOST, config.PGDATABASE = "db", "tww"
    config.PGUSER, config.PGPASS, config.PGPORT = "postgres", "postgres", "5432"
    print("QGIS", Qgis.QGIS_VERSION, "DATABASE",
          DatabaseUtils.fetchone("SELECT version(), postgis_full_version()"), flush=True)
    return app


@pytest.fixture(scope="module")
def controls(qgis_app):
    for table, kind, wkt in [
        ("research_line", "LineString", "LINESTRING(2600000 1200000,2600100 1200000)"),
        ("research_polygon", "Polygon", "POLYGON((2600000 1200000,2600100 1200000,2600100 1200100,2600000 1200100,2600000 1200000))"),
    ]:
        DatabaseUtils.execute(f"CREATE TABLE public.{table} (id serial PRIMARY KEY, label text NOT NULL DEFAULT 'control', geom geometry({kind},2056) NOT NULL)")
        DatabaseUtils.execute(f"INSERT INTO public.{table}(geom) VALUES (ST_GeomFromText('{wkt}',2056))")


@pytest.fixture(scope="module")
def wastewater(qgis_app):
    importer = InterlisImporterExporter()
    for name in ("test-dataset-organisations.xtf", "test-dataset-DSS.xtf"):
        importer.interlis_import(xtf_file_input=str(DATA / name))
    print("DSS_FIXTURE_LOADED", flush=True)


def choose_cut(layer, polygon):
    for feature in layer.getFeatures():
        geom = feature.geometry()
        if geom.isEmpty() or not geom.isGeosValid():
            continue
        if polygon:
            center = geom.pointOnSurface().asPoint()
            box = geom.boundingBox()
            cut = [QgsPointXY(box.xMinimum()-1, center.y()),
                   QgsPointXY(box.xMaximum()+1, center.y())]
        else:
            length = geom.length()
            if length <= 0:
                continue
            center = geom.interpolate(length/2).asPoint()
            a = geom.interpolate(length*0.49).asPoint()
            b = geom.interpolate(length*0.51).asPoint()
            dx, dy = b.x()-a.x(), b.y()-a.y()
            norm = math.hypot(dx, dy)
            if not norm:
                continue
            radius = max(length*0.1, 0.1)
            cut = [QgsPointXY(center.x()-dy/norm*radius, center.y()+dx/norm*radius),
                   QgsPointXY(center.x()+dy/norm*radius, center.y()-dx/norm*radius)]
        probe = feature.geometry()
        result = probe.splitGeometry(cut, False)
        if result[0] == Qgis.GeometryOperationResult.Success and result[1]:
            return feature, cut
    pytest.fail("FIXTURE_ERROR: no valid geometry with a successful geometry-only cut")


def snapshot(table, column, polygon):
    measure = "ST_Area" if polygon else "ST_Length"
    return DatabaseUtils.fetchone(
        f"SELECT count(*), coalesce(sum({measure}({column})),0) FROM {table}"
    )


def run_split(project, layer, mode, table, column, polygon):
    assert layer.isValid(), "FIXTURE_ERROR: invalid layer"
    assert layer.featureCount() > 0, "FIXTURE_ERROR: empty layer"
    project.setTransactionMode(mode)
    assert project.transactionMode() == mode
    feature, cut = choose_cut(layer, polygon)
    before = snapshot(table, column, polygon)
    print("BASELINE", mode.name, layer.name(), before, feature.id(), flush=True)
    messages = []
    log = QgsApplication.messageLog()
    def record(message, tag, level):
        messages.append((tag, str(level), message))
    log.messageReceived.connect(record)
    result = None
    rollback_ok = None
    try:
        assert layer.startEditing(), "EDIT_START_FAILED"
        layer.selectByIds([feature.id()])
        layer.beginEditCommand("Native feature split")
        result = layer.splitFeatures(cut)
        if result == Qgis.GeometryOperationResult.Success:
            layer.endEditCommand()
        else:
            layer.destroyEditCommand()
        print("SPLIT_RESULT", mode.name, layer.name(), str(result), flush=True)
    finally:
        if layer.isEditable():
            rollback_ok = layer.rollBack()
        log.messageReceived.disconnect(record)
        for message in messages:
            print("QGIS_LOG", *message, flush=True)
    after = snapshot(table, column, polygon)
    print("ROLLBACK_RESULT", mode.name, layer.name(), rollback_ok, before, after, flush=True)
    assert rollback_ok, "ROLLBACK_FAILED"
    assert after[0] == before[0], "ROLLBACK_COUNT_CHANGED"
    assert math.isclose(after[1], before[1], rel_tol=1e-9, abs_tol=1e-7), "ROLLBACK_GEOMETRY_CHANGED"
    assert result == Qgis.GeometryOperationResult.Success, "NATIVE_SPLIT_FAILED"
    assert not any("SAVEPOINT can only be used in transaction blocks" in m[2] for m in messages), "SAVEPOINT_FAILED"


@pytest.mark.parametrize("mode", MODES, ids=lambda m: m.name)
@pytest.mark.parametrize("table,polygon", [("research_line", False), ("research_polygon", True)])
def test_plain_postgis(controls, mode, table, polygon):
    project = QgsProject.instance()
    project.clear()
    try:
        layer = QgsVectorLayer(f"service='pg_tww' key='id' srid=2056 table=\"public\".\"{table}\" (geom)", table, "postgres")
        project.addMapLayer(layer)
        run_split(project, layer, mode, f"public.{table}", "geom", polygon)
    finally:
        project.clear()


@pytest.mark.parametrize("mode", MODES, ids=lambda m: m.name)
@pytest.mark.parametrize("layer_id,table,column,polygon", [
    ("vw_tww_reach", "tww_app.vw_tww_reach", "progression3d_geometry", False),
    ("vw_tww_catchment_area_19f915c1_ae7d_4175_a699_a56b30b1d3ab", "tww_app.vw_tww_catchment_area", "perimeter_geometry", True),
])
def test_official_teksi_project(wastewater, mode, layer_id, table, column, polygon):
    project = QgsProject.instance()
    project.clear()
    try:
        assert project.read(str(PROJECT)), "FIXTURE_ERROR: official project not loaded"
        layer = project.mapLayer(layer_id)
        assert layer is not None, "FIXTURE_ERROR: target layer absent"
        run_split(project, layer, mode, table, column, polygon)
    finally:
        project.clear()

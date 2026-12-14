"""Regression probe using the actual QGIS algorithm and a real DSS export."""
import argparse
import ast
import functools
import json
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path("/usr/src")
sys.path[:0] = [str(ROOT / "plugin"), "/usr/share/qgis/python/plugins"]
from qgis.testing import start_app
from qgis.core import (
    Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsDataSourceUri,
    QgsPalLayerSettings, QgsProject, QgsTextFormat, QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)

parser = argparse.ArgumentParser()
parser.add_argument("mode", choices=("baseline", "candidate", "export"))
args = parser.parse_args()
app = start_app()
from processing.core.Processing import Processing
from teksi_wastewater.interlis.processing_algs.extractlabels_interlis import ExtractlabelsInterlisAlgorithm

print("QGIS:", Qgis.QGIS_VERSION, "Python:", sys.version, "partial descriptor:", hasattr(functools.partial, "__get__"), flush=True)
algorithm = ExtractlabelsInterlisAlgorithm()
expected_fail = args.mode == "baseline" and hasattr(functools.partial, "__get__")
try:
    algorithm.initAlgorithm()
except TypeError as exc:
    assert expected_fail and "ExtractlabelsInterlisAlgorithm" in str(exc), str(exc)
    print("EXPECTED BASELINE FAILURE:", exc, flush=True)
else:
    assert not expected_fail, "Expected Python descriptor incompatibility not reproduced"
    assert algorithm.displayName()
    assert len(algorithm.parameterDefinitions()) >= 10
    assert algorithm.tr("Output labels file")
    assert ExtractlabelsInterlisAlgorithm.tr("Output labels file")
    print("ALGORITHM INITIALIZATION PASS", flush=True)
if args.mode != "export":
    sys.exit(0)

from teksi_wastewater.processing_provider.provider import TwwProcessingProvider
from teksi_wastewater.interlis.interlis_importer_exporter import InterlisImporterExporter
from teksi_wastewater.interlis import config

Processing.initialize()
registry = QgsApplication.processingRegistry()
provider = TwwProcessingProvider()
assert registry.addProvider(provider)
assert registry.algorithmById("native:extractlabels") is not None
assert registry.algorithmById("tww:extractlabels_interlis") is not None

# Match TestInterlis.setUp(): the Python config does not inherit the
# container's libpq service automatically when constructing ili2pg arguments.
from teksi_wastewater.utils.database_utils import DatabaseUtils

db = DatabaseUtils.databaseConfig
db.PGHOST = "db"
db.PGDATABASE = "tww"
db.PGUSER = "postgres"
db.PGPASS = "postgres"
db.PGPORT = "5432"
assert DatabaseUtils.fetchone("SELECT current_database()")[0] == "tww"

data = ROOT / "plugin/tests/qgis/data"
for filename in ("test-dataset-organisations.xtf", "test-dataset-DSS.xtf"):
    InterlisImporterExporter().interlis_import(xtf_file_input=str(data / filename))

project = QgsProject.instance()
project.setCrs(QgsCoordinateReferenceSystem("EPSG:2056"))

def add_layer(name, geometry, label=True):
    uri = QgsDataSourceUri()
    uri.setConnection("db", "5432", "tww", "postgres", "postgres")
    uri.setDataSource("tww_app", name, geometry, "", "obj_id")
    layer = QgsVectorLayer(uri.uri(False), name, "postgres")
    assert layer.isValid(), (name, layer.error().message())
    assert layer.featureCount() > 0, name
    if label:
        settings = QgsPalLayerSettings()
        settings.fieldName = "identifier"
        assert layer.fields().indexFromName("identifier") >= 0, name
        settings.setFormat(QgsTextFormat())
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        layer.setLabelsEnabled(True)
    project.addMapLayer(layer)
    return layer

add_layer("vw_tww_wastewater_structure", "situation3d_geometry")
add_layer("vw_tww_reach", "progression3d_geometry")
# A catchment layer is optional to the algorithm; include it if valid and nonempty.
uri = QgsDataSourceUri()
uri.setConnection("db", "5432", "tww", "postgres", "postgres")
uri.setDataSource("tww_app", "vw_tww_catchment_area", "perimeter_geometry", "", "obj_id")
catch = QgsVectorLayer(uri.uri(False), "vw_tww_catchment_area", "postgres")
if catch.isValid() and catch.featureCount() > 0:
    project.addMapLayer(catch)

exporter = InterlisImporterExporter()
with tempfile.TemporaryDirectory() as tmp:
    labels = Path(tmp) / "labels.geojson"
    exporter._export_labels_file(False, [0], str(labels), config.MODEL_NAME_DSS)
    features = json.loads(labels.read_text())["features"]
    annotated = [f for f in features if f["properties"].get("tww_obj_id")]
    assert annotated, "No actual annotated labels produced"
    assert all(f["properties"]["scale"] == "Leitungskataster" for f in annotated)
    print("LABEL EXTRACTION PASS:", len(annotated), "annotated features", flush=True)
    # Do not supply labels_file: require full production export to extract labels itself.
    exporter.interlis_export(
        xtf_file_output=str(Path(tmp) / "with-labels.xtf"),
        export_models=[config.MODEL_NAME_DSS],
        selected_labels_scales_indices=[0],
        user_interaction=False,
        logs_next_to_file=True,
    )
    xtfs = list(Path(tmp).glob("*.xtf"))
    assert xtfs, "No XTF produced"
    classes = [e.tag.rsplit("}",1)[-1] for p in xtfs for e in ET.parse(p).iter()]
    label_classes = [tag for tag in classes if tag.lower().endswith("_text")]
    assert label_classes, "XTF has no label objects"
    print("FULL DSS XTF EXPORT WITH LABELS PASS:", len(label_classes), "label objects", flush=True)

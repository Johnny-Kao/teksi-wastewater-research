"""Run in a disposable QGIS Desktop process via --code, with a real test DB.

The original plugin class, map tools, provider, QAction, dock widget and
selection controller are all exercised. No production classes are mocked.
"""
import os
import sys
import traceback
from pathlib import Path

from qgis.core import (
    Qgis, QgsApplication, QgsDataSourceUri, QgsFeature, QgsProject, QgsVectorLayer,
)
from qgis.PyQt.QtCore import QTimer
from qgis.PyQt.QtWidgets import QApplication
from qgis.utils import iface

ROOT = Path(os.environ["TWW_ROOT"])
MODE = os.environ["TWW_MODE"]
RESULT = Path(os.environ["TWW_RESULT"])
sys.path.insert(0, str(ROOT / "plugin"))
sys.path.insert(0, str(Path(QgsApplication.pkgDataPath()) / "python/plugins"))

def layer(name, fields, rows=()):
    uri = "Point?crs=EPSG:2056" + "".join(f"&field={f}:string" for f in fields)
    lyr = QgsVectorLayer(uri, name, "memory")
    assert lyr.isValid() and lyr.id().startswith(name), name
    for row in rows:
        feat = QgsFeature(lyr.fields())
        feat.setAttributes(list(row))
        assert lyr.dataProvider().addFeatures([feat])[0]
    return lyr

def load_fixture():
    project = QgsProject.instance()
    project.clear()
    reach = layer("vw_tww_reach",
                  ["rp_from_fk_wastewater_networkelement", "rp_to_fk_wastewater_networkelement"],
                  [("n1", "n2")])
    nodes = layer("vw_tww_wastewater_node", ["obj_id"], [("n1",), ("n2",), ("other",)])
    catch = layer("vw_tww_catchment_area",
                  ["fk_wastewater_networkelement_ww_current",
                   "fk_wastewater_networkelement_rw_current",
                   "fk_wastewater_networkelement_ww_planned",
                   "fk_wastewater_networkelement_rw_planned"],
                  [("n1", "", "", ""), ("other", "", "", "")])
    uri = QgsDataSourceUri()
    uri.setConnection("db", "5432", "tww", "postgres", "postgres")
    uri.setDataSource("public", "issue1275_structure", "geom", "", "id")
    structure = QgsVectorLayer(uri.uri(False), "vw_tww_wastewater_structure", "postgres")
    assert structure.isValid(), structure.error().message()
    for lyr in (reach, nodes, catch, structure,
                layer("vw_network_node", ["obj_id", "type"]),
                layer("vw_network_segment", ["obj_id", "type", "from_obj_id", "to_obj_id", "length_calc"])):
        project.addMapLayer(lyr)
    QApplication.processEvents()
    return reach, nodes, catch, structure

def exercise():
    from processing.core.Processing import Processing
    Processing.initialize()
    from teksi_wastewater import classFactory

    project = QgsProject.instance()
    reach, nodes, catch, structure = load_fixture()
    plugin = classFactory(iface)
    plugin.initGui()
    action = plugin.selectionExtenderAction
    assert plugin._tww_available and plugin.upstreamAction.isEnabled()
    initially_enabled = action.isEnabled()
    print(f"QGIS {Qgis.QGIS_VERSION} {MODE}: preloaded enabled={initially_enabled}", flush=True)
    assert initially_enabled == (MODE == "candidate")
    project.addMapLayer(layer("unrelated", []))
    assert action.isEnabled() == initially_enabled
    # Both versions must be usable after normal close/open.
    project.clear()
    assert not action.isEnabled()
    reach, nodes, catch, structure = load_fixture()
    assert action.isEnabled()
    action.trigger()
    QApplication.processEvents()
    widget = plugin.selectionExtenderWidget
    assert widget is not None and widget.isVisible() and action.isChecked()
    reach.selectAll()
    widget.Select.click()
    QApplication.processEvents()
    assert {f["obj_id"] for f in nodes.selectedFeatures()} == {"n1", "n2"}
    assert {f["wn_obj_id"] for f in structure.selectedFeatures()} == {"n1", "n2"}
    assert catch.selectedFeatureCount() == 1
    assert reach.selectedFeatureCount() == 1
    widget.close()
    QApplication.processEvents()
    assert not action.isChecked()
    project.clear()
    assert not action.isEnabled()
    plugin.unload()
    print(f"{MODE}: desktop lifecycle and related-object selection PASS", flush=True)

def run():
    try:
        exercise()
        RESULT.write_text("PASS", encoding="utf-8")
        status = 0
    except BaseException:
        traceback.print_exc()
        RESULT.write_text("FAIL", encoding="utf-8")
        status = 1
    sys.stdout.flush()
    sys.stderr.flush()
    # Dedicated disposable desktop process; avoid unrelated shutdown dialogs.
    os._exit(status)

QTimer.singleShot(1000, run)

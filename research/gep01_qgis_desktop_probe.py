"""Run inside the actual QGIS Desktop application via --code."""
import faulthandler
import os
import sys
import time
import traceback

from qgis.PyQt.QtCore import QTimer, Qt
from qgis.PyQt.QtWidgets import QTableView
from qgis.core import QgsEditorWidgetSetup, QgsProject, Qgis
from qgis.utils import iface

MODE = os.environ.get("GEP01_MODE", "original")
PROJECT = "/usr/src/project/teksi_wastewater.qgs"
STATE = {}
faulthandler.enable()
faulthandler.dump_traceback_later(60, repeat=True)


def log(*args):
    print(*args, flush=True)


def guarded(fn):
    def run():
        try:
            fn()
        except BaseException:
            traceback.print_exc()
            sys.stderr.flush()
            os._exit(2)
    return run


@guarded
def begin():
    log("DESKTOP_READY", Qgis.QGIS_VERSION, MODE)
    project = QgsProject.instance()
    if project.fileName() != PROJECT:
        log("PROJECT_READ_START")
        assert iface.addProject(PROJECT)
    layers = project.mapLayersByName("vw_tww_log_card")
    assert len(layers) == 1 and layers[0].isValid(), layers
    layer = layers[0]
    rows = [(str(f["obj_id"]), str(f["fk_next_special_building"])) for f in layer.getFeatures()]
    assert len(rows) == 6, rows
    log("PROJECT_LOADED", rows)
    idx = layer.fields().indexFromName("fk_next_special_building")
    main_idx = layer.fields().indexFromName("fk_main_structure")
    assert idx >= 0 and main_idx >= 0
    log("WIDGET", layer.editorWidgetSetup(idx).type(), layer.editorWidgetSetup(idx).config())
    if MODE == "text":
        layer.setEditorWidgetSetup(idx, QgsEditorWidgetSetup("TextEdit", {}))
    elif MODE == "plain-label":
        layer.setDisplayExpression('"obj_id"')
    elif MODE == "both-text":
        for i in (idx, main_idx):
            layer.setEditorWidgetSetup(i, QgsEditorWidgetSetup("TextEdit", {}))
    # Ensure both relation fields are visible for actual rendering.
    config = layer.attributeTableConfig()
    cols = config.columns()
    for col in cols:
        if col.name in ("fk_next_special_building", "fk_main_structure"):
            col.hidden = False
    config.setColumns(cols)
    layer.setAttributeTableConfig(config)
    iface.setActiveLayer(layer)
    STATE["layer"] = layer
    QTimer.singleShot(500, open_table)


@guarded
def open_table():
    log("ATTRIBUTE_TABLE_OPEN_START")
    start = time.monotonic()
    dialog = iface.showAttributeTable(STATE["layer"])
    log("ATTRIBUTE_TABLE_OPEN_RETURNED", round(time.monotonic() - start, 3))
    assert dialog is not None
    STATE["dialog"] = dialog
    dialog.resize(1400, 800)
    dialog.show()
    log("ATTRIBUTE_TABLE_RESIZE")
    QTimer.singleShot(1000, inspect_table)


@guarded
def inspect_table():
    dialog = STATE["dialog"]
    tables = [t for t in dialog.findChildren(QTableView)
              if t.model() is not None and t.model().rowCount() == 6]
    assert tables, "No attribute table with six fixture rows"
    table = max(tables, key=lambda t: t.model().columnCount())
    model = table.model()
    log("TABLE", model.rowCount(), model.columnCount())
    for row in range(model.rowCount()):
        for col in range(model.columnCount()):
            value = model.data(model.index(row, col), Qt.ItemDataRole.DisplayRole)
            log("CELL", row, col, value)
    STATE["table"] = table
    STATE["ticks"] = 0
    QTimer.singleShot(200, heartbeat)


@guarded
def heartbeat():
    STATE["ticks"] += 1
    t = STATE["ticks"]
    dialog = STATE["dialog"]
    dialog.resize(1200 + (t % 2) * 200, 700 + (t % 2) * 100)
    log("GUI_HEARTBEAT", t)
    if t < 10:
        QTimer.singleShot(300, heartbeat)
    else:
        log("GUI_DONE")
        # Each scenario runs in an isolated desktop process. Do not let
        # unrelated project-save dialogs or shutdown hooks alter its result.
        os._exit(0)


QTimer.singleShot(1000, begin)

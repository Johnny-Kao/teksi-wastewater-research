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
faulthandler.dump_traceback_later(20, repeat=True)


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
    display_fields = ("ss_function", "ma_function", "ii_kind")
    original_expression = layer.displayExpression()
    log("RAW_DISPLAY_INPUTS", [(str(f["obj_id"]), [str(f[n]) for n in display_fields]) for f in layer.getFeatures()])
    if MODE == "nested-lookup":
        expr = original_expression
        for name in display_fields:
            config = layer.editorWidgetSetup(layer.fields().indexFromName(name)).config()
            dictionary = project.mapLayer(config["Layer"])
            assert dictionary is not None and dictionary.isValid()
            token = f'represent_value("{name}")'
            replacement = f"""if("{name}" IS NULL, NULL, coalesce(attribute(get_feature('{dictionary.id()}', '{config["Key"]}', "{name}"), '{config["Value"]}'), concat('(', "{name}", ')')))"""
            assert expr.count(token) == 1
            expr = expr.replace(token, replacement)
        layer.setDisplayExpression(expr)
    elif MODE.startswith("mask-"):
        # The mask selects which original formatter calls remain. Every
        # widget, reference, and other part of the expression stays identical.
        mask = MODE.removeprefix("mask-")
        assert len(mask) == 3 and set(mask) <= {"0", "1"}
        expr = original_expression
        for name, keep in zip(display_fields, mask):
            token = f'represent_value("{name}")'
            assert expr.count(token) == 1, (name, expr)
            if keep == "0":
                expr = expr.replace(token, f'"{name}"')
        layer.setDisplayExpression(expr)
    elif MODE == "null-guard":
        expr = original_expression
        for name in display_fields:
            token = f'represent_value("{name}")'
            assert expr.count(token) == 1
            expr = expr.replace(token, f'if("{name}" IS NULL, NULL, {token})')
        layer.setDisplayExpression(expr)
    elif MODE == "text":
        layer.setEditorWidgetSetup(idx, QgsEditorWidgetSetup("TextEdit", {}))
    elif MODE == "plain-label":
        layer.setDisplayExpression('"obj_id"')
    elif MODE == "both-text":
        for i in (idx, main_idx):
            layer.setEditorWidgetSetup(i, QgsEditorWidgetSetup("TextEdit", {}))
    elif MODE in ("all-text", "non-fk-text"):
        for i, field in enumerate(layer.fields()):
            if MODE == "non-fk-text" and field.name() in ("fk_next_special_building", "fk_main_structure"):
                continue
            layer.setEditorWidgetSetup(i, QgsEditorWidgetSetup("TextEdit", {}))
    log("DISPLAY_EXPRESSION", repr(layer.displayExpression()))
    log("LAYER_FIELDS", [(i, f.name(), layer.editorWidgetSetup(i).type()) for i, f in enumerate(layer.fields())])
    log("COLUMN_CONFIG", [(c.name, c.hidden) for c in layer.attributeTableConfig().columns()])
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
    for t in tables:
        log("TABLE_CANDIDATE", t.objectName(), t.isVisible(), type(t.model()).__name__)
    table = max(tables, key=lambda t: (t.isVisible(), t.model().columnCount()))
    model = table.model()
    headers = [str(model.headerData(c, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole)) for c in range(model.columnCount())]
    log("TABLE", model.rowCount(), model.columnCount(), headers)
    STATE["table"] = table
    STATE["headers"] = headers
    STATE["ticks"] = 0
    QTimer.singleShot(200, heartbeat)


@guarded
def heartbeat():
    STATE["ticks"] += 1
    t = STATE["ticks"]
    dialog = STATE["dialog"]
    dialog.resize(1200 + (t % 2) * 200, 700 + (t % 2) * 100)
    log("GUI_HEARTBEAT", t)
    if t == 2:
        table = STATE["table"]
        table.horizontalScrollBar().setValue(table.horizontalScrollBar().maximum())
        log("GUI_SCROLL_RIGHT")
    if t == 4:
        STATE["table"].horizontalScrollBar().setValue(0)
        log("GUI_SCROLL_LEFT")
    if t < 10:
        QTimer.singleShot(300, heartbeat)
    else:
        log("GUI_RESPONSIVE")
        QTimer.singleShot(100, probe_cells)


@guarded
def probe_cells():
    # Manual model access is a distinct diagnostic, never a proxy for whether
    # the actual GUI is responsive. Record the field BEFORE each access.
    table = STATE["table"]
    model = table.model()
    headers = STATE["headers"]
    targets = ("fk_next_special_building", "fk_main_structure")
    indices = [i for i, h in enumerate(headers) if h in targets]
    assert len(indices) == 2, headers
    for col in indices:
        for row in range(model.rowCount()):
            log("FK_CELL_START", row, col, headers[col])
            value = model.data(model.index(row, col), Qt.ItemDataRole.DisplayRole)
            log("FK_CELL_DONE", row, col, headers[col], value)
    log("FK_DONE")
    if MODE == "full-scan":
        for col in range(model.columnCount()):
            log("CELL_START", 0, col, headers[col])
            value = model.data(model.index(0, col), Qt.ItemDataRole.DisplayRole)
            log("CELL_DONE", 0, col, headers[col], value)
    log("GUI_DONE")
    os._exit(0)


QTimer.singleShot(1000, begin)

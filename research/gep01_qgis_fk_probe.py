"""Research-only GUI probe. Run in the upstream QGIS Docker test environment."""
import faulthandler
import sys
import time
from pathlib import Path

from qgis.PyQt.QtCore import Qt
from qgis.core import QgsApplication, QgsEditorWidgetSetup, QgsFeatureRequest, QgsProject, Qgis
from qgis.gui import QgsAttributeEditorContext, QgsDualView, QgsGui, QgsMapCanvas, QgsMessageBar
from qgis.testing import start_app

faulthandler.enable()
APP = start_app()
ROOT = Path("/usr/src")
CARD = "ch080qwzSK000001"


def log(*args):
    print(*args, flush=True)


def configure():
    from teksi_wastewater.utils.database_utils import DatabaseUtils
    cfg = DatabaseUtils.databaseConfig
    cfg.PGHOST = "db"
    cfg.PGDATABASE = "tww"
    cfg.PGUSER = "postgres"
    cfg.PGPASS = "postgres"
    cfg.PGPORT = "5432"


def import_data():
    configure()
    from teksi_wastewater.interlis.interlis_importer_exporter import InterlisImporterExporter
    from teksi_wastewater.utils.database_utils import DatabaseUtils
    for name in ("test-dataset-organisations.xtf", "test-dataset-DSS.xtf"):
        InterlisImporterExporter().interlis_import(
            xtf_file_input=str(ROOT / "plugin/tests/qgis/data" / name)
        )
    rows = DatabaseUtils.fetchall("SELECT obj_id, fk_next_special_building, fk_main_structure FROM tww_od.log_card ORDER BY obj_id")
    log("IMPORTED", rows)
    assert len(rows) == 6, rows
    log("IMPORT_DONE")


def probe(mode):
    project = QgsProject.instance()
    canvas = QgsMapCanvas()
    message_bar = QgsMessageBar()
    registry = QgsGui.editorWidgetRegistry()
    if not registry.factories():
        registry.initEditors(canvas, message_bar)
    assert registry.factory("RelationReference") is not None
    log("GUI_REGISTRY_READY", len(registry.factories()))
    log("VERSION", Qgis.QGIS_VERSION, "MODE", mode)
    assert project.read(str(ROOT / "project/teksi_wastewater.qgs"))
    layers = project.mapLayersByName("vw_tww_log_card")
    assert len(layers) == 1 and layers[0].isValid()
    layer = layers[0]
    log("PROJECT_LOADED", layer.featureCount(), layer.displayExpression())
    rows = [(str(f["obj_id"]), str(f["fk_next_special_building"])) for f in layer.getFeatures()]
    log("ROWS", rows)
    assert len(rows) == 6, rows
    idx = layer.fields().indexFromName("fk_next_special_building")
    main_idx = layer.fields().indexFromName("fk_main_structure")
    assert idx >= 0 and main_idx >= 0
    log("WIDGET", layer.editorWidgetSetup(idx).type(), layer.editorWidgetSetup(idx).config())
    if mode == "text":
        layer.setEditorWidgetSetup(idx, QgsEditorWidgetSetup("TextEdit", {}))
    elif mode == "plain-label":
        layer.setDisplayExpression('"obj_id"')
    elif mode == "both-text":
        for i in (idx, main_idx):
            layer.setEditorWidgetSetup(i, QgsEditorWidgetSetup("TextEdit", {}))
    canvas.setLayers([layer])
    # Separately exercise the actual field formatter before constructing the view.
    for field_idx in (idx, main_idx):
        setup = layer.editorWidgetSetup(field_idx)
        formatter = QgsApplication.fieldFormatterRegistry().fieldFormatter(setup.type())
        config = setup.config()
        log("FORMATTER_START", layer.fields()[field_idx].name())
        # RelationReference's C++ cache is not convertible through SIP.
        # The formatter accepts an invalid QVariant and resolves without a cache.
        for feature in layer.getFeatures():
            log("FORMATTED", feature["obj_id"], formatter.representValue(layer, field_idx, config, None, feature[field_idx]))
        log("FORMATTER_DONE", layer.fields()[field_idx].name())
    context = QgsAttributeEditorContext()
    context.setMapCanvas(canvas)
    context.setMainMessageBar(message_bar)
    view = QgsDualView()
    log("DUAL_VIEW_INIT")
    view.init(layer, canvas, QgsFeatureRequest(), context)
    log("DUAL_VIEW_INIT_DONE")
    view.resize(1200, 700)
    view.show()
    APP.processEvents()
    table = view.tableView()
    model = table.model()
    log("TABLE", model.rowCount(), model.columnCount())
    assert model.rowCount() == 6, model.rowCount()
    # Query all displayed values; the formatter runs for non-null FK cells.
    for row in range(model.rowCount()):
        for col in range(model.columnCount()):
            value = model.data(model.index(row, col), Qt.ItemDataRole.DisplayRole)
            log("CELL", row, col, value)
    start = time.monotonic()
    while time.monotonic() - start < 1.0:
        APP.processEvents()
        time.sleep(0.02)
    log("GUI_DONE")
    view.close()
    canvas.close()


if __name__ == "__main__":
    if sys.argv[1] == "import":
        import_data()
    else:
        probe(sys.argv[1])

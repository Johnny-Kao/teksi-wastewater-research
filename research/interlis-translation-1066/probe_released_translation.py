"""Inspect real released Qt catalogs and both INTERLIS settings dialogs."""
import importlib
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

root = Path(sys.argv[1])
locale = sys.argv[2]
order = sys.argv[3]
sys.path[:0] = [str(root.parent), "/usr/share/qgis/python/plugins"]
from qgis.testing import start_app
from qgis.core import Qgis
from qgis.PyQt.QtCore import QCoreApplication, QTranslator
app = start_app()

from teksi_wastewater.utils.translation import setup_i18n
algorithm_module = "teksi_wastewater.interlis.processing_algs.extractlabels_interlis"
print("ENV", Qgis.QGIS_VERSION, sys.version.split()[0], root, locale, order, flush=True)
print("CATALOG_FILES", [p.name for p in (root / "i18n").glob("*.qm")], flush=True)
catalog = QTranslator()
loaded = catalog.load(str(root / "i18n" / ("tww-plugin_" + locale)))
print("CATALOG_LOAD", loaded, flush=True)

if order == "early":
    importlib.import_module(algorithm_module)
else:
    # Check the actual top-level plugin import chain before setup_i18n().
    try:
        importlib.import_module("teksi_wastewater.teksi_wastewater_plugin")
    except Exception as exc:
        print("PLUGIN_IMPORT_ERROR", repr(exc), flush=True)
    print("ALGORITHM_IMPORTED_BEFORE_SETUP", algorithm_module in sys.modules, flush=True)

setup_i18n(locale)
module = importlib.import_module(algorithm_module)
algorithm = module.ExtractlabelsInterlisAlgorithm
ctx = "ExtractlabelsInterlisAlgorithm"
sources = ["Leitungskataster", "Werkplan 1:250", "Werkplan 1:500",
           "Uebersichtsplan 1:10000", "Uebersichtsplan 1:5000", "Uebersichtsplan 1:2000"]
for source, (_, cached, _) in zip(sources, algorithm.AVAILABLE_SCALES):
    direct = QCoreApplication.translate(ctx, source)
    row = dict(source=source, catalog=catalog.translate(ctx, source),
               runtime=direct, cached=cached, stale=(direct != cached))
    print("SCALE", json.dumps(row, ensure_ascii=False), flush=True)

from teksi_wastewater.interlis.gui.interlis_export_settings_dialog import InterlisExportSettingsDialog
from teksi_wastewater.interlis.gui.interlis_import_settings_dialog import InterlisImportSettingsDialog
export = InterlisExportSettingsDialog(None)
imp = InterlisImportSettingsDialog(None)
for filename, dlg in [("interlis_export_settings_dialog.ui", export), ("interlis_import_settings_dialog.ui", imp)]:
    ui = ET.parse(root / "interlis/gui" / filename)
    context = ui.findtext("class")
    print("DIALOG", filename, "context", context, "title", dlg.windowTitle(), flush=True)
    for widget in ui.iter("widget"):
        name = widget.get("name")
        obj = dlg if name == context else getattr(dlg, name, None)
        for prop in widget.findall("property"):
            string = prop.find("string")
            if string is None or string.get("notr") == "true":
                continue
            key = prop.get("name")
            if key not in ("text", "title", "windowTitle") or obj is None:
                continue
            text = string.text or ""
            getter = getattr(obj, key, None)
            rendered = getter() if callable(getter) else None
            print("UI", json.dumps(dict(widget=name, source=text,
                catalog=catalog.translate(context, text),
                runtime=QCoreApplication.translate(context, text),
                rendered=rendered), ensure_ascii=False), flush=True)

for key, checkbox in export.scale_checkboxes.items():
    print("CHECKBOX", key, checkbox.text(), flush=True)
print("LIMIT_SELECTION", export.limit_checkbox.text(), flush=True)
try:
    alg = algorithm()
    alg.initAlgorithm()
    print("INITIALIZATION PASS", flush=True)
except TypeError as exc:
    print("INITIALIZATION TYPEERROR", str(exc), flush=True)
print("PROBE COMPLETE", flush=True)

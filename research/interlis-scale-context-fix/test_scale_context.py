"""Verify B independently: preserve existing catalog keys and actual GUI labels."""
import argparse
import ast
import sys
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("mode", choices=("patch", "baseline", "candidate"))
p.add_argument("root", type=Path)
p.add_argument("locale", nargs="?", default="fr_CH")
args = p.parse_args()
sources = [
    "Leitungskataster", "Werkplan 1:250", "Werkplan 1:500",
    "Uebersichtsplan 1:10000", "Uebersichtsplan 1:5000", "Uebersichtsplan 1:2000",
]
path = args.root / "interlis/processing_algs/extractlabels_interlis.py"
if args.mode == "patch":
    s = path.read_text()
    for source in sources:
        old = f'tr("{source}")'
        new = f'QCoreApplication.translate("@default", "{source}")'
        assert s.count(old) == 1, old
        s = s.replace(old, new)
    # The tuple now contains a localized display label; do not translate it twice.
    old = 'options=[f"{self.tr(i[1])} [1:{i[2]}]" for i in self.AVAILABLE_SCALES],'
    assert s.count(old) == 1
    s = s.replace(old, 'options=[f"{i[1]} [1:{i[2]}]" for i in self.AVAILABLE_SCALES],')
    ast.parse(s)
    path.write_text(s)
    print("B PATCH APPLIED (A binding unchanged)", flush=True)
    sys.exit(0)

sys.path[:0] = [str(args.root.parent), "/usr/share/qgis/python/plugins"]
from qgis.testing import start_app
from qgis.core import Qgis, QgsSettings
from qgis.PyQt.QtCore import QCoreApplication, QTranslator
app = start_app()
from teksi_wastewater.utils.translation import setup_i18n
setup_i18n(args.locale)
from teksi_wastewater.interlis.processing_algs.extractlabels_interlis import ExtractlabelsInterlisAlgorithm
from teksi_wastewater.interlis.gui.interlis_export_settings_dialog import InterlisExportSettingsDialog

catalog = QTranslator()
loaded = catalog.load(str(args.root / "i18n" / ("tww-plugin_" + args.locale)))
assert loaded == (not args.locale.startswith("en")), (args.locale, loaded)
expected = [QCoreApplication.translate("@default", text) for text in sources]
if args.locale.startswith("fr"):
    assert all(src != text for src, text in zip(sources, expected)), expected
else:
    # Missing translations must retain original labels, not become empty.
    assert all(expected), expected
scales = ExtractlabelsInterlisAlgorithm.AVAILABLE_SCALES
assert [s[2] for s in scales] == [1000, 250, 500, 10000, 5000, 2000]
assert [s[0] for s in scales] == [
    "Leitungskataster", "Werkplan.250", "Werkplan.500",
    "Uebersichtsplan.UeP10", "Uebersichtsplan.UeP5", "Uebersichtsplan.UeP2",
]
actual = [s[1] for s in scales]
if args.mode == "baseline" and args.locale.startswith("fr"):
    assert actual == sources and actual != expected
elif args.mode == "candidate":
    assert actual == expected, (actual, expected)

settings = QgsSettings()
settings.setValue("tww_plugin/last_selected_scales", ",".join([scales[0][0], scales[2][0]]))
dialog = InterlisExportSettingsDialog(None)
dialog.labels_groupbox.setChecked(True)
assert list(dialog.scale_checkboxes) == [s[0] for s in scales]
assert dialog.selected_labels_scales_indices == [0, 2]
rendered = [box.text() for box in dialog.scale_checkboxes.values()]
assert rendered == [f"{label} [1:{scale}]" for (_, label, scale) in scales]
# B is intentionally independent of A and C.
assert dialog.limit_checkbox.text().startswith("Limit to selection (")
algorithm = ExtractlabelsInterlisAlgorithm()
try:
    algorithm.initAlgorithm()
except TypeError as exc:
    import functools
    assert hasattr(functools.partial, "__get__") and "ExtractlabelsInterlisAlgorithm" in str(exc)
    print("A STILL PRESENT (expected; outside B)", flush=True)
else:
    assert algorithm.parameterDefinition(algorithm.INPUT_SCALES).options() == rendered
print("B", args.mode, Qgis.QGIS_VERSION, args.locale, "actual:", actual, "GUI:", rendered, "PASS", flush=True)

"""Issue #1275: differential test of real upstream initGui and project callbacks.

Use genuine QGIS project, memory layers, Qt actions and toolbar. Stub unrelated
network, database and processing components; this is not a full plugin E2E.
"""
import ast
import sys
from pathlib import Path
from unittest.mock import Mock

from qgis.core import Qgis, QgsApplication, QgsProject, QgsVectorLayer
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMainWindow, QToolBar

root = Path(sys.argv[1]).resolve()
source_path = root / "plugin/teksi_wastewater/teksi_wastewater_plugin.py"
source = source_path.read_text()
check = "        # Handle the case where a project is already open when the plugin loads\n        self._check_tww_layers()\n\n"
anchor = "        self.selectionExtenderController = TwwSelectionExtender(self.iface)\n"
assert source.count(check) == source.count(anchor) == 1
fixed = source.replace(check, "").replace(anchor, anchor + "\n" + check.rstrip() + "\n")
methods = {"initGui", "_on_layers_added", "_check_tww_layers",
           "_on_tww_project_available", "_on_tww_project_unavailable",
           "_on_project_cleared"}

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
print("QGIS:", Qgis.QGIS_VERSION, flush=True)

class StubApplication:
    getThemeIcon = staticmethod(QgsApplication.getThemeIcon)
    processingRegistry = staticmethod(lambda: Mock())

def make_plugin(code):
    tree = ast.parse(code)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef)
               and n.name == "TeksiWastewaterPlugin")
    selected = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in methods]
    assert {n.name for n in selected} == methods
    required = next(n for n in tree.body if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "REQUIRED_LAYERS" for t in n.targets))
    manager = ast.parse((root / "plugin/teksi_wastewater/utils/twwlayermanager.py").read_text())
    manager_class = next(n for n in manager.body if isinstance(n, ast.ClassDef))
    cls.body = selected + ast.parse("""def __getattr__(self, name):
    value = Mock()
    setattr(self, name, value)
    return value
def tr(self, text):
    return text
""").body
    module = ast.fix_missing_locations(ast.Module(body=[required, manager_class, cls], type_ignores=[]))
    import os
    env = dict(os=os, Mock=Mock, QIcon=QIcon, QAction=QAction, QToolBar=QToolBar,
               QgsApplication=StubApplication, QgsProject=QgsProject,
               plugin_root_path=lambda: str(source_path.parent),
               TwwGraphManager=Mock(), TwwTreeMapTool=Mock(),
               TwwMapToolConnectNetworkElements=Mock(),
               TwwProcessingProvider=Mock(), TwwSelectionExtender=Mock())
    exec(compile(module, str(source_path), "exec"), env)
    return env["TeksiWastewaterPlugin"], sorted(env["REQUIRED_LAYERS"])

def add_layers(names):
    for name in names:
        layer = QgsVectorLayer("Point?crs=EPSG:2056", name, "memory")
        assert layer.isValid() and layer.id().startswith(name), layer.id()
        project.addMapLayer(layer)

def check_state(plugin, available):
    assert plugin._tww_available == available, "wrong project state"
    others = [b for b in plugin.toolbarButtons if b is not plugin.selectionExtenderAction]
    assert all(b.isEnabled() == available for b in others), "other action changed"
    assert plugin.connectNetworkElementsAction.isEnabled() == available
    return plugin.selectionExtenderAction.isEnabled() == available

def run_case(code, case):
    project.clear()
    cls, names = make_plugin(code)
    window = QMainWindow()
    plugin = cls()
    plugin.iface = Mock()
    plugin.iface.mainWindow.return_value = window
    plugin._get_main_menu_action = lambda: QAction(window)
    if case in ("preloaded", "preloaded_then_unrelated", "preloaded_close_reopen"):
        add_layers(names)
    elif case == "partial":
        add_layers(names[:-1])
    try:
        plugin.initGui()
        if case == "preloaded":
            return check_state(plugin, True)
        if case == "preloaded_then_unrelated":
            add_layers(["unrelated"])
            return check_state(plugin, True)
        if case == "empty":
            return check_state(plugin, False)
        if case == "partial":
            return check_state(plugin, False)
        if case == "late_layers":
            assert check_state(plugin, False)
            add_layers(names)
            return check_state(plugin, True)
        if case == "partial_completed":
            add_layers(names[:-1])
            assert check_state(plugin, False)
            add_layers(names[-1:])
            return check_state(plugin, True)
        if case == "close":
            add_layers(names)
            assert check_state(plugin, True)
            project.clear()
            return check_state(plugin, False)
        if case == "preloaded_close_reopen":
            project.clear()
            assert check_state(plugin, False)
            add_layers(names)
            return check_state(plugin, True)
        raise AssertionError(case)
    finally:
        for signal, callback in ((project.layersAdded, plugin._on_layers_added),
                                 (project.readProject, plugin._check_tww_layers),
                                 (project.cleared, plugin._on_project_cleared)):
            try:
                signal.disconnect(callback)
            except TypeError:
                pass
        project.clear()
        if isinstance(plugin.toolbar, QToolBar):
            plugin.toolbar.deleteLater()
        window.deleteLater()
        app.processEvents()

cases = ("preloaded", "preloaded_then_unrelated", "empty", "partial",
         "late_layers", "partial_completed", "close", "preloaded_close_reopen")
expected_baseline_failures = {"preloaded", "preloaded_then_unrelated"}
for label, code in (("baseline", source), ("candidate", fixed)):
    failures = set()
    for case in cases:
        ok = run_case(code, case)
        print(f"{label} {case}: {'PASS' if ok else 'FAIL'}", flush=True)
        if not ok:
            failures.add(case)
    expected = expected_baseline_failures if label == "baseline" else set()
    assert failures == expected, (label, failures, expected)
    print(f"{label}: {len(cases)-len(failures)}/{len(cases)} passed", flush=True)
print("Differential regression: PASS", flush=True)

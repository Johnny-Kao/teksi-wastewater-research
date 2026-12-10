"""Verify the shipped QGIS maplayer configuration against real PostgreSQL rows."""
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from qgis.PyQt.QtXml import QDomDocument
from qgis.core import QgsDataSourceUri, QgsProject, QgsVariantUtils, QgsVectorLayer
from qgis.testing import start_app

app = start_app()
path = Path("/usr/src/project/teksi_wastewater.qgs")
name = "vw_catchment_area_totals_aggregated"
element = next(
    item for item in ET.parse(path).getroot().findall(".//projectlayers/maplayer")
    if item.findtext("layername") == name
)
doc = QDomDocument()
doc.setContent(ET.tostring(element, encoding="unicode"))
# readXml() decodes derived-layer settings; readLayerXml() also restores
# the source and provider, as the real QgsProject loading path does.
control = QgsVectorLayer(element.findtext("datasource"), "provider control", "postgres")
assert control.isValid(), control.error().message()
project = QgsProject.instance()
project.setFileName(str(path))
assert project.readLayer(doc.documentElement()), "QgsProject.readLayer failed"
layer = project.mapLayer(element.findtext("id"))
assert layer is not None
assert layer.isValid(), layer.error().message()
uri = QgsDataSourceUri(layer.source())
assert (uri.schema(), uri.table(), uri.keyColumn()) == ("tww_app", name, "obj_id")
assert layer.providerType() == "postgres"
fields = layer.fields()
index = fields.indexFromName("topology_valid")
assert index == 13, fields.names()
assert layer.editFormConfig().readOnly(index)
assert layer.editorWidgetSetup(index).type() == "CheckBox"
columns = layer.attributeTableConfig().columns()
assert any(c.name == "topology_valid" and not c.hidden for c in columns)
assert any(tab.name() == "topology_valid" for tab in layer.editFormConfig().tabs())
features = list(layer.getFeatures())
assert len(features) == 4, len(features)
invalid = [f for f in features if f["topology_valid"] is False]
valid = [f for f in features if f["topology_valid"] is True]
if sys.argv[1] == "cycle":
    assert len(invalid) == 3 and len(valid) == 1
    assert valid[0]["population"] == 30
    for f in invalid:
        assert all(QgsVariantUtils.isNull(f[field]) for field in fields.names() if field not in ("obj_id", "topology_valid"))
else:
    assert not invalid
    assert sorted(f["population"] for f in valid) == [30, 40, 60, 70]
print("QGIS shipped layer provider / table / form config / readonly / actual aggregate rows:", sys.argv[1], "PASS", flush=True)

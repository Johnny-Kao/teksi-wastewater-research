"""Run the real upstream INTERLIS importer/exporter on the official XTF.

The fixture is the upstream 102-reach dataset, not an invented import.
Inspect supplied lengths, imported values, ordinary view edits and export.
"""
from decimal import Decimal
from pathlib import Path
import xml.etree.ElementTree as ET

from qgis.testing import start_app
from teksi_wastewater.interlis import config
from teksi_wastewater.interlis.interlis_importer_exporter import InterlisImporterExporter
from teksi_wastewater.utils.database_utils import DatabaseUtils

start_app()


def lengths(path):
    result = {}
    for el in ET.parse(path).getroot().iter():
        if not el.tag.endswith(".Haltung") or not el.get("TID"):
            continue
        values = [child.text for child in el if child.tag.split("}")[-1].lower()=="laengeeffektiv"]
        result[el.get("TID")]=Decimal(values[0]) if values and values[0] else None
    return result


def test_import_length_roundtrip():
    db=DatabaseUtils.databaseConfig
    db.PGHOST="db"
    db.PGDATABASE="tww"
    db.PGUSER="postgres"
    db.PGPASS="postgres"
    db.PGPORT="5432"
    data=Path(__file__).parent/"data"
    source=data/"test-dataset-DSS.xtf"
    expected=lengths(source)
    assert len(expected)==102
    InterlisImporterExporter().interlis_import(xtf_file_input=str(data/"test-dataset-organisations.xtf"))
    InterlisImporterExporter().interlis_import(xtf_file_input=str(source))
    stored=dict(DatabaseUtils.fetchall("SELECT obj_id,length_effective FROM tww_od.reach"))
    common=set(expected)&set(stored)
    changed=[(oid,str(expected[oid]),str(stored[oid])) for oid in sorted(common)
             if expected[oid]!=stored[oid]]
    print("IMPORT_LENGTH_RESULT",len(expected),len(stored),len(common),"mismatches",len(changed),changed[:10],flush=True)
    assert common==set(expected)
    # Export before any edit, using the exact production exporter.
    output=Path(__file__).parent/"output"
    output.mkdir(exist_ok=True)
    original=output/"length_origin_before.xtf"
    InterlisImporterExporter().interlis_export(xtf_file_output=str(original),
        export_models=[config.MODEL_NAME_DSS],logs_next_to_file=True,user_interaction=False)
    exported=lengths(original)
    common_export=set(stored)&set(exported)
    export_diff=[(oid,str(stored[oid]),str(exported[oid])) for oid in sorted(common_export)
                 if stored[oid]!=exported[oid]]
    print("EXPORT_LENGTH_RESULT",len(exported),len(common_export),"mismatches",len(export_diff),export_diff[:10],flush=True)
    assert len(common_export)==len(expected)
    DatabaseUtils.execute("UPDATE tww_app.vw_tww_reach SET remark='length research edit'")
    edited=dict(DatabaseUtils.fetchall("SELECT obj_id,length_effective FROM tww_od.reach"))
    edit_diff=[(oid,str(stored[oid]),str(edited[oid])) for oid in sorted(common)
               if stored[oid]!=edited[oid]]
    print("IMPORTED_REMARK_RESULT","changed",len(edit_diff),"of",len(common),edit_diff[:15],flush=True)
    assert len(edited)==len(stored)

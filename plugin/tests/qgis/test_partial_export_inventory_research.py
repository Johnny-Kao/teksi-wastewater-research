"""Research-only grouped inventory of actual intermediate export dependencies."""
import json
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from .test_interlis import TestInterlis, TEST_DATASET_DSS, TEST_DATASET_ORGANISATIONS
from .test_issue745_research import FIELDS
from teksi_wastewater.interlis import config
from teksi_wastewater.interlis.interlis_importer_exporter import InterlisImporterExporter
from teksi_wastewater.interlis.interlis_model_mapping.interlis_exporter_to_intermediate_schema import (
    InterlisExporterToIntermediateSchema,
)
from teksi_wastewater.utils.database_utils import DatabaseUtils


class InventoryComplete(Exception):
    pass


class TestPartialExportInventory(TestInterlis):
    def test_actual_dependency_inventory(self):
        io = InterlisImporterExporter()
        io.interlis_import(xtf_file_input=self._get_data_filename(TEST_DATASET_ORGANISATIONS))
        io = InterlisImporterExporter()
        io.interlis_import(xtf_file_input=self._get_data_filename(TEST_DATASET_DSS))
        ca = "ch080qwzEZ001008"
        included = "ch080qwzSK000001"
        excluded = "ch080qwzSK000002"
        with DatabaseUtils.PsycopgConnection() as db:
            with db.cursor() as cur:
                cur.execute("SELECT obj_id, fk_pwwf_wastewater_node FROM tww_od.log_card WHERE obj_id IN (%s,%s)", (included, excluded))
                nodes = dict(cur.fetchall())
                assert set(nodes) == {included, excluded}
                assert nodes[included] and nodes[excluded] and nodes[included] != nodes[excluded]
                cur.execute("UPDATE tww_od.catchment_area SET fk_wastewater_networkelement_rw_planned=%s WHERE obj_id=%s", (nodes[included], ca))
                assert cur.rowcount == 1
            db.commit()

        def set_refs(target):
            with DatabaseUtils.PsycopgConnection() as db:
                with db.cursor() as cur:
                    cur.execute("UPDATE tww_od.catchment_area SET " + ", ".join(f"{name}=%s" for name, _ in FIELDS) + " WHERE obj_id=%s", (*([target] * 4), ca))
                    assert cur.rowcount == 1
                db.commit()

        original = InterlisExporterToIntermediateSchema._export
        results = {}
        policy = "baseline"

        def probe(exporter):
            original(exporter)
            session = exporter.abwasser_session
            session.flush()
            connection = session.connection()
            inspector = inspect(connection)
            schema = config.ABWASSER_SCHEMA
            quote = connection.dialect.identifier_preparer.quote_identifier

            def qualified(s, t):
                return quote(s) + "." + quote(t)

            # Research-only boundary policy: an association with neither endpoint
            # in scope is not itself a reason to expand the user's network.
            # One-sided and in-scope associations remain untouched.
            omitted = []
            if policy == "scoped_association":
                assoc = qualified(schema, "messstelle_referenzstelleassoc")
                station = qualified(schema, "messstelle")
                omitted = [list(r) for r in connection.exec_driver_sql(
                    f"DELETE FROM {assoc} a WHERE "
                    f"NOT EXISTS (SELECT 1 FROM {station} s WHERE s.t_id=a.referenzstelleref) "
                    f"AND NOT EXISTS (SELECT 1 FROM {station} s WHERE s.t_id=a.messstelle_referenzstelleassocref) "
                    "RETURNING referenzstelleref, messstelle_referenzstelleassocref"
                ).fetchall()]

            tid_to_source = {
                tid: str(key[1])
                for key, tid in exporter.tid_maker._autoincrementer.items()
                if isinstance(key, tuple) and len(key) == 3
            }
            report = {"checked": 0, "skipped_composite": [], "violations": [], "counts": {}, "refs": [],
                      "omitted_associations": [[tid_to_source.get(tid) for tid in row] for row in omitted],
                      "exported_objects": []}
            object_ids = set()
            for table in inspector.get_table_names(schema=schema):
                source = qualified(schema, table)
                cols = {c["name"]: c for c in inspector.get_columns(table, schema=schema)}
                if "t_ili_tid" in cols:
                    object_ids.update(str(r[0]) for r in connection.exec_driver_sql(
                        f"SELECT t_ili_tid FROM {source} WHERE t_ili_tid IS NOT NULL"
                    ))
                if table in {"stammkarte", "einzugsgebiet", "ueberlauf", "abwasserknoten", "abwassernetzelement", "messstelle"}:
                    report["counts"][table] = connection.exec_driver_sql(f"SELECT count(*) FROM {source}").scalar()
                for fk in inspector.get_foreign_keys(table, schema=schema):
                    if len(fk["constrained_columns"]) != 1:
                        report["skipped_composite"].append(fk["name"])
                        continue
                    field = fk["constrained_columns"][0]
                    target_field = fk["referred_columns"][0]
                    target = qualified(fk["referred_schema"] or schema, fk["referred_table"])
                    col = quote(field)
                    tcol = quote(target_field)
                    source_id = "s.t_id" if "t_id" in cols else f"s.{col}"
                    count = connection.exec_driver_sql(
                        f"SELECT count(*) FROM {source} s WHERE s.{col} IS NOT NULL "
                        f"AND NOT EXISTS (SELECT 1 FROM {target} t WHERE t.{tcol}=s.{col})"
                    ).scalar()
                    report["checked"] += 1
                    if count:
                        samples = connection.exec_driver_sql(
                            f"SELECT {source_id}, s.{col} FROM {source} s WHERE s.{col} IS NOT NULL "
                            f"AND NOT EXISTS (SELECT 1 FROM {target} t WHERE t.{tcol}=s.{col}) LIMIT 5"
                        ).fetchall()
                        report["violations"].append({
                            "constraint": fk["name"], "source": table, "field": field,
                            "target": fk["referred_table"], "count": count,
                            "sql_nullable": cols[field]["nullable"],
                            "samples": [list(r) for r in samples],
                            "missing_source_ids": sorted({
                                tid_to_source.get(r[0], f"unmapped:{r[0]}")
                                for r in connection.exec_driver_sql(
                                    f"SELECT DISTINCT s.{col} FROM {source} s WHERE s.{col} IS NOT NULL "
                                    f"AND NOT EXISTS (SELECT 1 FROM {target} t WHERE t.{tcol}=s.{col})"
                                )
                            }),
                        })
            report["exported_objects"] = sorted(object_ids)
            report["exported_count"] = len(object_ids)
            # Cross-check each detected relationship using the real PostgreSQL
            # constraint, in its own savepoint so one failure cannot mask others.
            print("PARTIAL_EXPORT_ANTI_JOIN", label, json.dumps({k: v for k, v in report.items() if k != "exported_objects"}, default=str), flush=True)
            for item in report["violations"]:
                constraint = qualified(schema, item["constraint"])
                # Use the same Core connection for both SAVEPOINT and query.
                # Session.begin_nested() creates its savepoint lazily and a
                # direct connection call may bypass that ORM transaction.
                savepoint = connection.begin_nested()
                try:
                    connection.exec_driver_sql(f"SET CONSTRAINTS {constraint} IMMEDIATE")
                except IntegrityError as exc:
                    actual = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
                    item["native_constraint"] = actual
                    assert actual == item["constraint"], (actual, item)
                else:
                    raise AssertionError(f"FK inventory disagrees with PostgreSQL: {item}")
                finally:
                    savepoint.rollback()
                assert connection.exec_driver_sql("SELECT 1").scalar() == 1
                print("PARTIAL_EXPORT_NATIVE_FK", label, actual, flush=True)
            # ili2pg stores the transfer ID on a mapped parent table.
            # Let the existing ORM resolve the joined inheritance instead
            # of assuming the physical catchment table owns t_ili_tid.
            cls = exporter.model_classes_interlis.einzugsgebiet
            report["refs"] = [
                list(row)
                for row in session.query(
                    cls.t_ili_tid, *(getattr(cls, role) for _, role in FIELDS)
                ).filter(cls.t_ili_tid == ca).all()
            ]
            assert len(report["refs"]) == 1, (label, report["refs"])
            results[label] = report
            compact = {k: v for k, v in report.items() if k != "exported_objects"}
            print("PARTIAL_EXPORT_INVENTORY", label, json.dumps(compact, default=str), flush=True)
            # Deliberate rollback of research-only intermediate mapping.
            raise InventoryComplete()

        for label, target, ids in (
            ("full", excluded, None),
            ("partial_null", None, [nodes[included]]),
            ("partial_included", included, [nodes[included]]),
            ("partial_excluded", excluded, [nodes[included]]),
            ("partial_both_nodes", excluded, [nodes[included], nodes[excluded]]),
        ):
            set_refs(target)
            with patch.object(InterlisExporterToIntermediateSchema, "_export", probe):
                try:
                    io.interlis_export(
                        xtf_file_output=self._get_output_filename(f"inventory-{label}.xtf"),
                        export_models=[config.MODEL_NAME_DSS],
                        limit_to_selection=ids is not None, selected_ids=ids,
                        user_interaction=False,
                    )
                except InventoryComplete:
                    pass
                else:
                    raise AssertionError("Inventory hook was not reached")
        # Candidate B/C: measure actual expansion through the existing mapper.
        # These adapters are intentionally confined to research: no duplicated
        # production relationship rules are proposed.
        def run_probe():
            with patch.object(InterlisExporterToIntermediateSchema, "_export", probe):
                try:
                    io.interlis_export(
                        xtf_file_output=self._get_output_filename(f"inventory-{label}.xtf"),
                        export_models=[config.MODEL_NAME_DSS],
                        limit_to_selection=True, selected_ids=sorted(selection),
                        user_interaction=False,
                    )
                except InventoryComplete:
                    pass
                else:
                    raise AssertionError("Inventory hook was not reached")
            return results[label]

        def resolve_network_ids(report):
            additions, unresolved = set(), []
            sql = {
                "stammkarte": "SELECT fk_pwwf_wastewater_node FROM tww_od.log_card WHERE obj_id=%s",
                "abwasserknoten": "SELECT obj_id FROM tww_od.wastewater_node WHERE obj_id=%s",
                "messstelle": "SELECT n.obj_id FROM tww_od.measuring_point m JOIN tww_od.wastewater_networkelement n ON n.fk_wastewater_structure=m.fk_wastewater_structure WHERE m.obj_id=%s",
            }
            with DatabaseUtils.PsycopgConnection() as db:
                with db.cursor() as cur:
                    for violation in report["violations"]:
                        for obj_id in violation["missing_source_ids"]:
                            statement = sql.get(violation["target"])
                            if statement:
                                cur.execute(statement, (obj_id,))
                                candidates = {r[0] for r in cur.fetchall() if r[0]}
                            else:
                                candidates = set()
                            if candidates:
                                additions.update(candidates)
                            else:
                                unresolved.append([violation["target"], obj_id])
            return additions, unresolved

        design = {}
        seed = {nodes[included]}
        set_refs(excluded)
        for policy in ("all_mapped_dependencies", "scoped_association"):
            selection = set(seed)
            steps = []
            base_objects = set(results["partial_excluded"]["exported_objects"])
            full_count = results["full"]["exported_count"]
            stop = "iteration_limit"
            for iteration in range(8):
                label = f"design_{policy}_{iteration}"
                report = run_probe()
                added, unresolved = resolve_network_ids(report)
                exported = set(report["exported_objects"])
                entry = {
                    "iteration": iteration, "selection": sorted(selection),
                    "network_count": len(selection),
                    "violations": len(report["violations"]),
                    "exported_count": len(exported),
                    "added_objects_vs_seed": len(exported - base_objects),
                    "removed_objects_vs_seed": len(base_objects - exported),
                    "full_export_count": full_count,
                    "next_network_ids": sorted(added - selection),
                    "unresolved": unresolved,
                    "omitted_associations": report["omitted_associations"],
                }
                steps.append(entry)
                print("PARTIAL_EXPORT_DESIGN_STEP", policy, json.dumps(entry), flush=True)
                if not report["violations"]:
                    stop = "closed"
                    break
                if not added - selection:
                    stop = "unresolved_or_no_progress"
                    break
                selection.update(added)
            design[policy] = {"stop": stop, "steps": steps}
        print("PARTIAL_EXPORT_DESIGN_SUMMARY", json.dumps(design), flush=True)
        Path(self._get_output_filename("issue745-design.json")).write_text(json.dumps(design, indent=2))
        Path(self._get_output_filename("issue745-inventory.json")).write_text(json.dumps(results, indent=2, default=str))
        assert not results["full"]["violations"], results["full"]
        expected = {f"einzugsgebiet_{role}_fkey" for _, role in FIELDS}
        for label in ("partial_null", "partial_included", "partial_both_nodes"):
            actual = {r["constraint"] for r in results[label]["violations"]}
            assert not expected.intersection(actual), (label, actual)
        actual = {r["constraint"] for r in results["partial_excluded"]["violations"]}
        assert expected <= actual, actual
        assert "ueberlauf_ueberlaufnachref_fkey" in {r["constraint"] for r in results["partial_null"]["violations"]}
        print("PARTIAL_EXPORT_INVENTORY VERIFIED", flush=True)

"""Isolate nested PostgreSQL iterator acquisition, without GUI timing."""
import faulthandler
import os
import sys
import time

from qgis.core import (
    QgsApplication, QgsExpression, QgsExpressionContext,
    QgsExpressionContextUtils, QgsFeature, QgsFeatureRequest, QgsProject, Qgis,
)
from qgis.testing import start_app

faulthandler.enable()
faulthandler.dump_traceback_later(15, repeat=True)
APP = start_app()
mode = sys.argv[1]
project = QgsProject.instance()
assert project.read("/usr/src/project/teksi_wastewater.qgs")
layer = project.mapLayersByName("vw_tww_log_card")[0]
assert layer.isValid()
fields = ("ss_function", "ma_function", "ii_kind")
original = layer.displayExpression()
lookup = original
dictionaries = []
for name in fields:
    config = layer.editorWidgetSetup(layer.fields().indexFromName(name)).config()
    dictionary = project.mapLayer(config["Layer"])
    assert dictionary is not None and dictionary.isValid(), (name, config)
    dictionaries.append(dictionary)
    token = f'represent_value("{name}")'
    replacement = f'if("{name}" IS NULL, NULL, coalesce(attribute(get_feature(\'{dictionary.id()}\', \'{config["Key"]}\', "{name}"), \'{config["Value"]}\'), concat(\'(\', "{name}", \')\')))'
    assert lookup.count(token) == 1
    lookup = lookup.replace(token, replacement)

def log(*args):
    print(*args, flush=True)

def iterate(target, nested=False):
    req = QgsFeatureRequest().setFlags(Qgis.FeatureRequestFlag.NoGeometry)
    req.setTimeout(500)
    req.setRequestMayBeNested(nested)
    it = target.getFeatures(req)
    f = QgsFeature()
    ok = it.nextFeature(f)
    return it, ok

def evaluate(expression, feature):
    ctx = QgsExpressionContext(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
    ctx.setFeature(feature)
    expr = QgsExpression(expression)
    assert expr.prepare(ctx), expr.evalErrorString()
    value = expr.evaluate(ctx)
    assert not expr.hasEvalError(), expr.evalErrorString()
    return str(value)

features = list(layer.getFeatures())
assert len(features) == 6
# Compare display outputs under normal conditions, before holding any iterators.
for f in features:
    expected = evaluate(original, f)
    got = evaluate(lookup, f)
    log("LABEL_COMPARE", f["obj_id"], repr(expected), repr(got), expected == got)
    assert expected == got, (f["obj_id"], expected, got)
log("LABEL_EQUIVALENCE_PASS")
target = next(f for f in features if str(f["fk_next_special_building"]) == str(f["obj_id"]))
expected = evaluate('represent_value("fk_next_special_building")', target)
limit = APP.maxConcurrentConnectionsPerPool()
log("POOL_LIMIT", limit, "PID", os.getpid(), "MODE", mode)
held = []
try:
    for i in range(limit):
        it, ok = iterate(layer)
        assert ok, ("Unable to acquire ordinary connection", i, limit)
        held.append(it)
    # Prove the dictionary uses this exact pool and spare connections work.
    for dictionary in dictionaries:
        it, ok = iterate(dictionary)
        it.close()
        assert not ok, ("Dictionary ordinary request did not wait", dictionary.name())
        it, ok = iterate(dictionary, nested=True)
        it.close()
        assert ok, ("Nested request did not acquire spare", dictionary.name())
        log("POOL_SATURATED_NESTED_SUCCEEDS", dictionary.name())
    held.pop().close()
    # One ordinary connection remains. RelationReference cache uses that
    # connection for its outer iterator, then evaluates display expressions.
    if mode == "lookup":
        layer.setDisplayExpression(lookup)
    log("EXPRESSION_START", mode, "held", len(held), "PID", os.getpid())
    start = time.monotonic()
    result = evaluate('represent_value("fk_next_special_building")', target)
    log("EXPRESSION_DONE", mode, round(time.monotonic()-start, 3), repr(result))
    assert result == expected, (expected, result)
    log("POOL_PROBE_DONE")
finally:
    for it in held:
        it.close()
# Avoid unrelated standalone QGIS destruction ordering.
os._exit(0)

"""Research-only native CLI comparison. Model bytes stay in disposable runner."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import time
import xml.etree.ElementTree as ET

ROOT = Path.cwd()
E = ROOT / "research-evidence"
E.mkdir(exist_ok=True)
CACHE = ROOT / ".research-cache"
CACHE.mkdir(exist_ok=True)
MODELS = ROOT / ".research-models"
MODELS.mkdir(exist_ok=True)
OUTPUT = ROOT / "plugin/tests/no_qgis/output"
manifest = json.loads((Path(__file__).parent / "models.json").read_text())
results = {}

def call(args, **kwargs):
    return sp.run(args, text=True, **kwargs)

def docker(*args, check=True):
    return call(["docker", *args], capture_output=True, check=check).stdout.strip()

def probe():
    url = "https://vsa.ch/models/ilimodels.xml"
    fmt = "%{http_code} %{remote_ip} %{content_type} dns=%{time_namelookup} connect=%{time_connect} tls=%{time_appconnect} ttfb=%{time_starttransfer} total=%{time_total} bytes=%{size_download}"
    for prefix, label in [([], "runner"), (["docker","compose","exec","-T","qgis"], "qgis")]:
        p = call(prefix + ["curl","-sS","-L","--max-time","15","-o","/dev/null","-w",fmt,url],capture_output=True)
        print("HTTP_PROBE", label, p.returncode, p.stdout, p.stderr, flush=True)

def cache_inventory():
    return [{"path":str(p.relative_to(CACHE)), "bytes":p.stat().st_size, "sha256":hashlib.sha256(p.read_bytes()).hexdigest()} for p in sorted(CACHE.rglob("*")) if p.is_file()]

def counters():
    cpu = docker("exec", qgis, "cat", "/sys/fs/cgroup/cpu.stat", check=False)
    net = docker("exec", qgis, "cat", "/proc/net/dev", check=False)
    memory = docker("exec", qgis, "cat", "/sys/fs/cgroup/memory.peak", check=False)
    usage = re.search(r"usage_usec\s+(\d+)", cpu)
    rx = tx = 0
    for line in net.splitlines():
        if ":" in line and line.split(":")[0].strip() != "lo":
            v = line.split(":")[1].split()
            rx += int(v[0])
            tx += int(v[8])
    return {"cpu_usec": int(usage.group(1)) if usage else None,"rx_bytes":rx,"tx_bytes":tx,"memory_peak_since_container_start": int(memory) if memory.isdigit() else None}

def payloads():
    out = {}
    for p in sorted(OUTPUT.glob("*.xtf")):
        # Only native final exports, not ilivalidator diagnostic logs.
        if p.name.count(".") != 1:
            continue
        try:
            root = ET.parse(p).getroot()
            data = next(x for x in root if x.tag.rsplit("}",1)[-1]=="DATASECTION")
            normalized = ET.canonicalize(ET.tostring(data, encoding="unicode"), strip_text=True, rewrite_prefixes=True)
            out[p.name] = {"bytes":p.stat().st_size,"data_sha256":hashlib.sha256(normalized.encode()).hexdigest()}
        except (ET.ParseError, StopIteration) as exc:
            out[p.name] = {"error":str(exc)}
    return out

# Research instrumentation only. A/B keep original Java arguments; C adds
# explicit local modeldir to every validator/ili2pg invocation.
helper = ROOT / "plugin/tests/helpers.py"
s = helper.read_text()
old = "docker compose exec qgis sh -c"
assert s.count(old) == 1
helper.write_text(s.replace(old, "docker compose exec -e ILI_CACHE -e TWW_RESEARCH_MODELDIR qgis sh -c"))
util = ROOT / "plugin/teksi_wastewater/interlis/utils/various.py"
s = util.read_text()
old = "        proc = subprocess.run(\n            shlex.split(command),"
assert s.count(old) == 1
util.write_text(s.replace(old, """        argv = shlex.split(command)
        modeldir = os.environ.get("TWW_RESEARCH_MODELDIR")
        if modeldir and "-jar" in argv:
            jar = argv.index("-jar") + 1
            if "ilivalidator" in argv[jar] or "ili2pg" in argv[jar]:
                argv[jar+1:jar+1] = ["--modeldir", modeldir]
        proc = subprocess.run(
            argv,"""))
qgis = docker("compose","ps","-q","qgis")
db = docker("compose","ps","-q","db")
assert qgis and db

# Bootstrap the same Java executable that upstream normally downloads lazily.
# Do not run any model resolution or import/export before the offline phase.
bootstrap = """
from pathlib import Path
from teksi_wastewater.interlis.utils.ili2db import InterlisTools
from teksi_wastewater.interlis import config
import hashlib
import json
tool = InterlisTools()
paths = [Path(tool.ili2pg_executable_path), Path(config.ILIVALIDATOR)]
assert all(p.is_file() for p in paths), paths
print("JAVA_TOOL_PREFLIGHT", json.dumps([{"name": p.name, "bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in paths]))
"""
start=time.monotonic()
prep=call(["docker","compose","exec","-T","qgis","sh","-c","cd /usr/src/plugin && python3 -c "+__import__("shlex").quote(bootstrap)],capture_output=True)
print(prep.stdout,prep.stderr,flush=True)
assert prep.returncode==0 and "JAVA_TOOL_PREFLIGHT" in prep.stdout, "Java tool bootstrap failed"
results["java_tool_bootstrap_seconds"]=round(time.monotonic()-start,3)
assert not cache_inventory(), "Bootstrap unexpectedly populated model cache"

def phase(label, local=False, selected=None, modeldir="/usr/src/.research-models"):
    if OUTPUT.exists():
        for p in OUTPUT.iterdir():
            if p.is_file():
                p.unlink()
    env = dict(os.environ, PYTHONPATH=str(ROOT), ILI_CACHE="/usr/src/.research-cache" if not local else "/usr/src/.research-offline-cache-"+label, TWW_RESEARCH_MODELDIR=modeldir if local else "")
    before = counters()
    old = cache_inventory()
    started = time.monotonic()
    log = E / (label+".log")
    with log.open("w") as f:
        proc = call(["pytest","plugin/tests/no_qgis","-v","-s","-c","plugin/pytest.ini","-m","no_qgis"] + (["-k", selected] if selected else []),env=env,stdout=f,stderr=sp.STDOUT)
    elapsed = time.monotonic()-started
    after = counters()
    new = cache_inventory()
    contents = log.read_text(errors="replace")
    summary = [l for l in contents.splitlines() if re.search(r"=+.*(?:passed|failed|error).*in \d",l, re.I)]
    result = {"exit":proc.returncode,"wall_seconds":round(elapsed,3),"pytest":summary[-1:] or [],"cpu_usec_delta":after["cpu_usec"]-before["cpu_usec"] if before["cpu_usec"] is not None and after["cpu_usec"] is not None else None,"rx_bytes_delta":after["rx_bytes"]-before["rx_bytes"],"tx_bytes_delta":after["tx_bytes"]-before["tx_bytes"],"memory_peak_since_container_start":after["memory_peak_since_container_start"],"cache_files_before":len(old),"cache_files_after":len(new),"new_cache_files":len(set(x["path"] for x in new)-set(x["path"] for x in old)),"resolver_lookup_log_lines":len(re.findall(r"lookup model",contents,re.I)),"export_payloads":payloads()}
    results[label]=result
    (E/(label+"-cache-inventory.json")).write_text(json.dumps(new,indent=2))
    print("PHASE_RESULT",label,json.dumps(result),flush=True)
    for line in [l for l in contents.splitlines() if re.search(r"modeldir|model(?:\(s\))? not found|error:|could not|not defined|unknown model|repository .* ignored|lookup model.*research-models",l,re.I)][:65]:
        print(label,line[:450],flush=True)
    return result

probe()
# Pin all model bytes before offline test; do not publish file contents.
# This HTTP fetch does not touch the native Java cache.
fetches=[]
for url,sha in manifest:
    filename=url.rsplit("/",1)[-1]
    path=MODELS/filename
    start=time.monotonic()
    p=call(["curl","-fsSL","--retry","2","--retry-delay","2","--max-time","25","-o",str(path),url],capture_output=True)
    ok=p.returncode==0 and path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest()==sha
    fetches.append({"url":url,"sha256":sha,"ok":ok,"bytes":path.stat().st_size if path.exists() else None,"seconds":round(time.monotonic()-start,3)})
    print("PINNED_FETCH",json.dumps(fetches[-1]),flush=True)
results["prefetch"]=fetches
# Direct official-source pins FIRST, before successful remote resolution.
assert len(manifest)==6
assert not cache_inventory()
if not all(x["ok"] for x in fetches):
    (E/"results.json").write_text(json.dumps(results,indent=2))
    raise SystemExit("Pinned source setup failed; offline test not executed")
networks=json.loads(docker("inspect",qgis))[0]["NetworkSettings"]["Networks"]
assert len(networks)==1, networks
original=next(iter(networks))
isolated="interlis-research-offline"
docker("network","create","--internal",isolated)
docker("network","connect","--alias","db",isolated,db)
docker("network","connect",isolated,qgis)
try:
    docker("network","disconnect",original,qgis)
    current=json.loads(docker("inspect",qgis))[0]["NetworkSettings"]["Networks"]
    assert list(current)==[isolated] and json.loads(docker("network","inspect",isolated))[0]["Internal"]
    assert not (ROOT/".research-offline-cache-C-direct-six").exists()
    results["offline_network_verified"]=True
    c=phase("C-direct-six",local=True)
finally:
    docker("network","connect",original,qgis)
    docker("network","disconnect",isolated,qgis)
    docker("network","disconnect",isolated,db)
    docker("network","rm",isolated)
a=phase("A-remote-cold")
inventory=cache_inventory()
print("NATIVE_CACHE_INVENTORY",json.dumps([x for x in inventory if x["path"].endswith(".ili")]),flush=True)
expected={sha for _,sha in manifest}
observed={x["sha256"] for x in inventory if x["path"].endswith(".ili")}
results["remote_cached_pin_matches"]={"matched":len(expected & observed),"expected":len(expected),"unique_cached_ili":len(observed)}
ap={k:x.get("data_sha256") for k,x in a["export_payloads"].items()}
cp={k:x.get("data_sha256") for k,x in c["export_payloads"].items()}
c["matches_A_canonical_data"]=a["exit"]==0 and c["exit"]==0 and len(ap)==5 and ap==cp and all(ap.values())
(E/"results.json").write_text(json.dumps(results,indent=2))
print("ABC_RESULTS",json.dumps(results),flush=True)
raise SystemExit(0 if c["matches_A_canonical_data"] and expected==observed else 1)

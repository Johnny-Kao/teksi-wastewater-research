"""Pinned INTERLIS fixtures for CI only. No changes to production defaults."""
import hashlib
import json
from pathlib import Path
import tempfile
import urllib.request
import xml.etree.ElementTree as ET

def digest(data, algorithm="sha256"):
    return hashlib.new(algorithm, data).hexdigest()

def fetch(url):
    with urllib.request.urlopen(url, timeout=20) as response:
        return response.read()

def prepare(lock, directory, download=fetch):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    names = [Path(row["file"]).name for row in lock]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate model filenames")
    if set(p.name for p in directory.glob("*.ili")) - set(names):
        raise ValueError("Unexpected model file in fixture directory")
    stats = {"hits": 0, "downloads": 0}
    for row, name in zip(lock, names):
        path = directory / name
        if path.is_file() and digest(path.read_bytes()) == row["sha256"]:
            stats["hits"] += 1
            continue
        data = download(row["repository"] + row["file"])
        if digest(data) != row["sha256"]:
            raise ValueError("SHA-256 mismatch: " + row["name"])
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(data)
        try:
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
        stats["downloads"] += 1
    return stats

def local(tag):
    return tag.rsplit("}", 1)[-1]

def repository_rows(data):
    root = ET.fromstring(data)
    if local(root.tag) != "TRANSFER":
        raise ValueError("Not an INTERLIS repository index")
    for node in root.iter():
        if not local(node.tag).endswith(".ModelMetadata"):
            continue
        fields = {local(e.tag): (e.text or "").strip() for e in node}
        if fields.get("SchemaLanguage") != "ili2_3" or fields.get("browseOnly","").lower() == "true":
            continue
        fields["dependencies"] = sorted({(e.text or "").strip() for child in node if local(child.tag) == "dependsOnModel" for e in child.iter() if local(e.tag) == "value"})
        yield fields

def check_updates(lock, download=fetch):
    # Follow official precursor links instead of sorting mixed date formats.
    # Ambiguous or broken histories fail closed; never change the lock here.
    indexes = {}
    updates = []
    known = {row["name"] for row in lock}
    for row in lock:
        repository = row["repository"]
        if repository not in indexes:
            indexes[repository] = list(repository_rows(download(repository + "ilimodels.xml")))
        entries = [e for e in indexes[repository] if e.get("Name") == row["name"]]
        versions = {e["Version"]:e for e in entries}
        if len(versions) != len(entries) or row["version"] not in versions:
            raise ValueError("Missing/ambiguous locked version: " + row["name"])
        version = row["version"]
        seen = set()
        while True:
            if version in seen:
                raise ValueError("Cyclic model history")
            seen.add(version)
            children = [e for e in entries if e.get("precursorVersion") == version]
            if not children:
                break
            if len(children) != 1:
                raise ValueError("Ambiguous successor: " + row["name"])
            version = children[0]["Version"]
        # Do not silently accept a disconnected newer lineage.
        chain = set()
        cursor = version
        while cursor:
            if cursor in chain or cursor not in versions:
                raise ValueError("Broken precursor chain: " + row["name"])
            chain.add(cursor)
            cursor = versions[cursor].get("precursorVersion")
        if chain != set(versions):
            raise ValueError("Disconnected versions: " + row["name"])
        current = versions[version]
        deps = current["dependencies"]
        file = current["File"]
        # Repository metadata is not trusted to select arbitrary URLs.
        if file.startswith("/") or "://" in file or ".." in file.split("/") or not file.endswith(".ili"):
            raise ValueError("Invalid model path")
        data = download(repository + file)
        if not current.get("md5") or digest(data,"md5") != current["md5"].lower():
            raise ValueError("Publisher MD5 mismatch: " + row["name"])
        candidate = dict(row, version=version, file=file, md5=current["md5"].lower(), sha256=digest(data), dependencies=deps)
        if set(deps) - known:
            raise ValueError("New dependency needs explicit review: " + row["name"])
        if dict(row, dependencies=sorted(row["dependencies"])) != candidate:
            updates.append({"old":row,"candidate":candidate})
    return updates

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("lock", type=Path)
    parser.add_argument("--prepare", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    lock = json.loads(args.lock.read_text())
    if args.prepare is not None:
        print(json.dumps(prepare(lock,args.prepare)))
    if args.check:
        updates = check_updates(lock)
        print(json.dumps({"updates":updates},indent=2))
        raise SystemExit(2 if updates else 0)

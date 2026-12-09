import tempfile
from pathlib import Path
import unittest
from model_fixtures import prepare, check_updates, digest

BASE = "https://example.invalid/"
def row(data=b"model-v1", **kwargs):
    return dict(name="M",version="1",repository=BASE,file="m1.ili",sha256=digest(data),md5=digest(data,"md5"),dependencies=[],**kwargs)

def xml_entry(version, file, data, precursor="", deps=()):
    dependency = "".join("<dependsOnModel><IliRepository20.ModelName_><value>"+x+"</value></IliRepository20.ModelName_></dependsOnModel>" for x in deps)
    return f"<IliRepository20.RepositoryIndex.ModelMetadata><Name>M</Name><SchemaLanguage>ili2_3</SchemaLanguage><Version>{version}</Version><File>{file}</File><md5>{digest(data,'md5')}</md5><precursorVersion>{precursor}</precursorVersion>{dependency}</IliRepository20.RepositoryIndex.ModelMetadata>"

def index(*entries):
    return ("<TRANSFER><DATASECTION>"+"".join(entries)+"</DATASECTION></TRANSFER>").encode()

def outage(url):
    raise OSError("simulated upstream outage")

class Cache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.lock = [row()]
        self.path = self.directory/"m1.ili"

    def test_cold_cache_download(self):
        self.assertEqual(prepare(self.lock,self.directory,lambda _:b"model-v1"),{"hits":0,"downloads":1})
        self.assertEqual(self.path.read_bytes(),b"model-v1")

    def test_warm_cache_during_outage(self):
        self.path.write_bytes(b"model-v1")
        self.assertEqual(prepare(self.lock,self.directory,outage),{"hits":1,"downloads":0})

    def test_cold_cache_during_outage(self):
        with self.assertRaises(OSError):
            prepare(self.lock,self.directory,outage)
        self.assertFalse(self.path.exists())

    def test_bad_download_not_installed(self):
        with self.assertRaisesRegex(ValueError,"SHA-256"):
            prepare(self.lock,self.directory,lambda _:b"<html>bad</html>")
        self.assertFalse(self.path.exists())

    def test_corrupt_cache_repaired(self):
        self.path.write_bytes(b"bad")
        self.assertEqual(prepare(self.lock,self.directory,lambda _:b"model-v1")["downloads"],1)
        self.assertEqual(self.path.read_bytes(),b"model-v1")

    def test_corrupt_cache_and_outage(self):
        self.path.write_bytes(b"bad")
        with self.assertRaises(OSError):
            prepare(self.lock,self.directory,outage)

    def test_unexpected_file(self):
        (self.directory/"extra.ili").write_bytes(b"unknown")
        with self.assertRaisesRegex(ValueError,"Unexpected"):
            prepare(self.lock,self.directory,outage)

class Updates(unittest.TestCase):
    def check(self,*entries,files=None):
        mapping={"ilimodels.xml":index(*entries),"m1.ili":b"model-v1","m2.ili":b"model-v2"}
        mapping.update(files or {})
        return check_updates([row()],lambda u:mapping[u.removeprefix(BASE)])

    def test_no_change(self):
        self.assertEqual(self.check(xml_entry("1","m1.ili",b"model-v1")),[])

    def test_successor_proposed_not_applied(self):
        original=row()
        updates=self.check(xml_entry("1","m1.ili",b"model-v1"),xml_entry("2","m2.ili",b"model-v2","1"))
        self.assertEqual(updates[0]["candidate"]["sha256"],digest(b"model-v2"))
        self.assertEqual(updates[0]["candidate"]["version"],"2")
        self.assertEqual(updates[0]["old"],original)

    def test_same_version_content_drift(self):
        updates=self.check(xml_entry("1","m1.ili",b"changed"),files={"m1.ili":b"changed"})
        self.assertEqual(updates[0]["candidate"]["sha256"],digest(b"changed"))

    def test_bad_publisher_digest(self):
        with self.assertRaisesRegex(ValueError,"MD5"):
            self.check(xml_entry("1","m1.ili",b"model-v1"),files={"m1.ili":b"changed"})

    def test_html_index(self):
        with self.assertRaises(ValueError):
            check_updates([row()],lambda _:b"<html/>")

    def test_outage(self):
        with self.assertRaises(OSError):
            check_updates([row()],outage)

    def test_new_dependency(self):
        with self.assertRaisesRegex(ValueError,"New dependency"):
            self.check(xml_entry("1","m1.ili",b"model-v1"),xml_entry("2","m2.ili",b"model-v2","1",["NEW"]))

    def test_ambiguous_successor(self):
        with self.assertRaisesRegex(ValueError,"Ambiguous"):
            self.check(xml_entry("1","m1.ili",b"model-v1"),xml_entry("2","m2.ili",b"model-v2","1"),xml_entry("3","m3.ili",b"model-v3","1"))

    def test_disconnected_lineage(self):
        with self.assertRaisesRegex(ValueError,"Disconnected"):
            self.check(xml_entry("1","m1.ili",b"model-v1"),xml_entry("2","m2.ili",b"model-v2"))

if __name__ == "__main__":
    unittest.main()

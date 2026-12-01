import tempfile

from django.test import SimpleTestCase, TestCase, override_settings

from apps.curation.jats_tables import project_tables
from apps.curation.models import Material, MaterialVersion, Passage
from apps.curation.storage import blob_path, store_blob

TABLE = b"""<table-wrap id="primary"><label>Table 1</label><caption><p>Outcomes</p></caption>
<table><thead><tr><th rowspan="2">Group</th><th colspan="2">Mortality</th></tr>
<tr><th>Estimate</th><th>p<xref ref-type="table-fn" rid="a">a</xref></th></tr></thead>
<tbody><tr><td rowspan="0">SMI cm<sup>2</sup></td><td>1.02</td><td>0.929</td></tr>
<tr><td>Missing</td><td></td></tr></tbody></table>
<table-wrap-foot><fn id="a"><label>a</label><p>Adjusted.</p></fn>
<p>Other note without id.</p></table-wrap-foot></table-wrap>"""


def wrap(tables):
    return b'<article xmlns="urn:jats"><body>' + tables + b"</body></article>"


class TableProjectionTests(SimpleTestCase):
    def test_multilevel_headers_spans_and_notes(self):
        table = project_tables(wrap(TABLE))[0]
        self.assertEqual(table["source_id"], "primary")
        self.assertEqual(table["columns"], 3)
        label, estimate, p_value = table["rows"][2]["cells"]
        self.assertEqual(label["rowspan"], 2)
        self.assertIn({"style": "sup", "value": "2"}, label["inline"])
        self.assertEqual(estimate["column"], 2)
        self.assertEqual(p_value["locator"], "table-wrap:1/r:3/c:3")
        self.assertEqual(table["rows"][3]["cells"][0]["column"], 2)
        self.assertEqual(table["rows"][1]["cells"][1]["footnote_refs"], ["a"])
        self.assertEqual(
            table["footnotes"][1], {"id": None, "text": "Other note without id."}
        )

    def test_unsupported_shapes_do_not_shift_cells_or_other_tables(self):
        cases = [
            b"<graphic/>",
            b"<table><tr><td rowspan='3'>Bad span</td></tr></table>",
            b"<table><tr><td/><td rowspan='2'/></tr><tr><td colspan='2'/></tr></table>",
            b"<table><tr><td><table/></td></tr></table>",
            b"<table><tr><td colspan='9999999'/></tr></table>",
            b"<table/><table/>",
        ]
        for unsupported in cases:
            with self.subTest(source=unsupported):
                raw = wrap(b"<table-wrap>" + unsupported + b"</table-wrap>" + TABLE)
                first, second = project_tables(raw)
                self.assertIn("unavailable", first)
                self.assertFalse(first["rows"])
                self.assertEqual(second["locator"], "table-wrap:2")
        nested = wrap(b"<sub-article>" + TABLE + b"</sub-article>")
        self.assertEqual(project_tables(nested), [])


class TableSourceApiTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = override_settings(CURATION_STORAGE_DIR=directory.name)
        settings.enable()
        self.addCleanup(settings.disable)
        material = Material.objects.create(
            title="Fixture", source_key="fixture:jats-tables"
        )
        self.version = MaterialVersion.objects.create(
            material=material,
            sha256=store_blob(wrap(TABLE)),
            media_type="application/jats+xml",
        )
        self.url = f"/api/v1/curation/knowledge/versions/{self.version.pk}/tables/"

    def test_read_only_source_identity_and_integrity(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["version_id"], str(self.version.pk))
        self.assertEqual(data["source_sha256"], self.version.sha256)
        self.assertEqual(data["tables"][0]["label"], "Table 1")
        self.assertEqual(self.client.post(self.url, {}).status_code, 405)
        self.assertFalse(Passage.objects.exists())
        blob_path(self.version.sha256).write_bytes(b"changed")
        self.assertEqual(self.client.get(self.url).status_code, 409)
        blob_path(self.version.sha256).unlink()
        self.assertEqual(self.client.get(self.url).status_code, 409)

    def test_only_valid_jats_paper_versions(self):
        for status, mime in [
            ("quarantined", "application/jats+xml"),
            ("valid", "application/pdf"),
        ]:
            self.version.integrity_status, self.version.media_type = status, mime
            self.version.save(update_fields=["integrity_status", "media_type"])
            self.assertEqual(self.client.get(self.url).status_code, 404)

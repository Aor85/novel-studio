import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import db  # noqa: E402
import exporter  # noqa: E402
import novel_writer  # noqa: E402


class TestNovelStudioCore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        db.init_db(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_crud_snapshot_restore_and_thai_fts(self):
        nid = db.create_novel({"title": "เงาจันทร์แห่งกรุงเก่า"}, db_path=self.db_path)
        meta = db.get_novel_meta(nid, db_path=self.db_path)
        self.assertEqual(len(meta["chapters"]), 1)
        cid = meta["chapters"][0]["id"]

        db.save_chapter(cid, {"title": "คืนฝนตก", "content": "ดาบโบราณเปล่งแสงสีคราม"}, db_path=self.db_path)
        db.save_chapter(
            cid,
            {"content": "ดาบโบราณแตกสลายกลางสายฝน"},
            snapshot_label="ก่อนแก้",
            db_path=self.db_path,
        )

        vers = db.list_chapter_versions(cid, db_path=self.db_path)
        self.assertEqual(len(vers), 1)

        res = db.search_novel(nid, "แตกสลาย", db_path=self.db_path)
        self.assertEqual(len(res["chapters"]), 1)
        self.assertEqual(res["chapters"][0]["id"], cid)

        restored = db.restore_chapter_version(cid, vers[0]["id"], db_path=self.db_path)
        self.assertEqual(restored["content"], "ดาบโบราณเปล่งแสงสีคราม")

    def test_import_preserves_empty_forbidden_words(self):
        nid = db.create_novel({"title": "ทดสอบ"}, db_path=self.db_path)
        data = db.export_novel_dict(nid, db_path=self.db_path)
        data["forbidden_words"] = ""
        db.import_novel_dict(data, novel_id=nid, db_path=self.db_path)
        after = db.export_novel_dict(nid, db_path=self.db_path)
        self.assertEqual(after["forbidden_words"], "")

    def test_sync_job_result_preserves_concurrent_user_edits(self):
        nid = db.create_novel({"title": "เรื่องยาว"}, db_path=self.db_path)
        ch2 = db.create_chapter(nid, {"title": "ตอนที่ 2"}, db_path=self.db_path)
        baseline = db.export_novel_dict(nid, db_path=self.db_path)

        # User edits title and chapter 2 while AI is writing chapter 1
        db.update_novel_meta(nid, {**baseline, "title": "ชื่อใหม่ที่ผู้ใช้แก้"}, db_path=self.db_path)
        db.save_chapter(ch2["id"], {"content": "เนื้อหาที่ผู้ใช้พิมพ์เอง"}, db_path=self.db_path)

        # AI finishes chapter 1 and updates story_memory
        updated = json.loads(json.dumps(baseline))
        updated["chapters"][0]["content"] = "เนื้อหาที่ AI เขียนตอนที่ 1"
        updated["chapters"][0]["summary"] = "สรุปตอน 1"
        updated["story_memory"] = "ความจำใหม่"

        db.sync_job_result(nid, updated, baseline, snapshot_label="AI", db_path=self.db_path)
        final = db.export_novel_dict(nid, db_path=self.db_path)
        self.assertEqual(final["title"], "ชื่อใหม่ที่ผู้ใช้แก้")
        self.assertEqual(final["story_memory"], "ความจำใหม่")
        self.assertEqual(final["chapters"][0]["content"], "เนื้อหาที่ AI เขียนตอนที่ 1")
        self.assertEqual(final["chapters"][1]["content"], "เนื้อหาที่ผู้ใช้พิมพ์เอง")

    def test_export_epub_valid_zip_and_xml(self):
        novel = {
            "title": 'นิยาย <ทดสอบ> & "อัญประกาศ"',
            "subtitle": "คำโปรย",
            "synopsis": "เรื่องย่อ A & B",
            "chapters": [{"number": 1, "title": "ตอนแรก <1>", "content": "ย่อหน้าแรก & สอง\n\nย่อหน้าสอง"}],
        }
        out_path = Path(self.tmp.name) / "book.epub"
        exporter.export_epub(novel, out_path)
        with zipfile.ZipFile(out_path, "r") as zf:
            names = zf.namelist()
            self.assertEqual(names[0], "mimetype")
            self.assertEqual(zf.getinfo("mimetype").compress_type, zipfile.ZIP_STORED)
            ET.fromstring(zf.read("OEBPS/content.opf"))
            ET.fromstring(zf.read("OEBPS/ch001.xhtml"))

    def test_parse_relaxed_json_and_atomic_save(self):
        raw = '```json\n{"title": "ทดสอบ", "chapters": [{"number": 1,},]}\n```'
        parsed = novel_writer.parse_relaxed_json(raw)
        self.assertEqual(parsed["title"], "ทดสอบ")
        out = Path(self.tmp.name) / "atomic.json"
        novel_writer.save_novel(out, parsed)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")), parsed)
        self.assertFalse(out.with_suffix(".json.tmp").exists())

    def test_reference_files_db_and_large_file_selection(self):
        ref_file = Path(self.tmp.name) / "world_bible.md"
        filler = "ย่อหน้าทั่วไปที่ไม่ได้กล่าวถึงเป้าหมาย " * 80
        ref_file.write_text(
            f"{filler}\n\nหอคอยแก้วจันทราตั้งอยู่กลางทะเลสาบและมีกฎห้ามจุดไฟในยามค่ำคืน\n\n{filler}",
            encoding="utf-8",
        )
        nid = db.create_novel({"title": "ทดสอบไฟล์อ้างอิง"}, db_path=self.db_path)
        meta = db.export_novel_dict(nid, db_path=self.db_path)
        meta["reference_files"] = [{"name": "ข้อมูลโลก", "path": str(ref_file), "keywords": "หอคอยแก้ว"}]
        db.update_novel_meta(nid, meta, db_path=self.db_path)

        loaded = db.export_novel_dict(nid, db_path=self.db_path)
        self.assertEqual(len(loaded["reference_files"]), 1)

        # Unrelated context -> skipped by keyword
        self.assertEqual(novel_writer.select_relevant_file_refs(loaded, "ฉากตลาดเช้า"), [])
        # Matching context -> extracts the relevant paragraph within budget
        picked = novel_writer.select_relevant_file_refs(loaded, "พระเอกเดินทางไปหอคอยแก้วจันทรา")
        self.assertEqual(len(picked), 1)
        self.assertIn("หอคอยแก้วจันทรา", picked[0][1])
        self.assertLessEqual(len(picked[0][1]), 2200)

    def test_read_stream_response_ollama_and_openai(self):
        ollama_lines = [
            json.dumps({"message": {"content": "สวัสดี"}, "done": False}).encode("utf-8") + b"\n",
            json.dumps({"message": {"content": "ชาวโลก"}, "done": True}).encode("utf-8") + b"\n",
        ]
        self.assertEqual(novel_writer._read_stream_response(ollama_lines, "ollama"), "สวัสดีชาวโลก")

        sse_lines = [
            'data: {"choices":[{"delta":{"content":"บทที่ 1 "}}]}\n'.encode("utf-8"),
            'data: {"choices":[{"delta":{"content":"ฝนตก"}}]}\n'.encode("utf-8"),
            b"data: [DONE]\n",
        ]
        self.assertEqual(novel_writer._read_stream_response(sse_lines, "lmstudio"), "บทที่ 1 ฝนตก")


if __name__ == "__main__":
    unittest.main()

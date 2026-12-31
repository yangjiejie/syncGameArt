"""在临时目录中验证打包、版本和忽略清单，绝不使用真实工程做包。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mygit_client as m


class ClientTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.src = root / "工程"
        self.src.mkdir()
        self.out = root / "输出"
        paths = dict(ROOT=root, OUT=self.out, PENDING=self.out / "pendingDelList.txt",
                     SNAPSHOT=root / "snapshot.json", CONFIG=root / "config.json",
                     UNDO_DEV=root / "undo", UNDO_REMOTE=root / "remote_undo")
        replace = patch.multiple(m, **{k: str(v) for k, v in paths.items()})
        replace.start()
        self.addCleanup(replace.stop)
        self.logs = []

    def write(self, name, data="text"):
        p = self.src / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data, encoding="utf-8")

    def make(self, operation, extra="", include=""):
        return operation(str(self.src), extra, include, self.logs.append)

    def versions(self):
        s = m.load_state()
        return s["base_version"], s["latest_version"], s["baseline_version"]

    def output_files(self):
        return {p.relative_to(self.out).as_posix() for p in self.out.rglob("*")
                if p.is_file() and p.name != "pendingDelList.txt"}

    def test_versions_and_package_contents(self):
        self.assertIsNone(m.load_state())
        self.assertFalse(self.make(m.make_hot))
        self.write("Assets/a.cs")
        self.write("Assets/b.cs")
        self.assertTrue(self.make(m.make_base))
        self.assertEqual(self.versions(), ("V1.0", "V1.0", "V1.0"))
        self.write("Assets/c.cs")
        self.assertTrue(self.make(m.make_hot))
        self.assertEqual(self.output_files(), {"Assets/c.cs"})
        self.assertEqual(self.versions(), ("V1.0", "V1.1", "V1.0"))
        self.write("Assets/d.cs")
        self.assertTrue(self.make(m.make_hot_last))
        self.assertEqual(self.output_files(), {"Assets/d.cs"})
        self.assertEqual(self.versions(), ("V1.0", "V1.2", "V1.0"))
        self.write("Assets/b.cs", "updated")
        full, inc = [], []
        m.preview_hot(str(self.src), "", "", "full", full.append)
        m.preview_hot(str(self.src), "", "", "incremental", inc.append)
        self.assertEqual(sum(line.startswith("  + ") for line in full), 2)
        self.assertEqual(sum(line.startswith("  + ") for line in inc), 0)
        self.assertEqual(self.versions(), ("V1.0", "V1.2", "V1.0"))
        self.assertTrue(self.make(m.make_hot))
        self.assertEqual(self.output_files(), {"Assets/b.cs", "Assets/c.cs", "Assets/d.cs"})
        self.assertEqual(self.versions(), ("V1.0", "V1.3", "V1.0"))
        self.assertTrue(self.make(m.make_base))
        self.assertEqual(self.versions(), ("V2.0", "V2.0", "V2.0"))
        m.undo_make(self.logs.append)
        self.assertEqual(self.versions(), ("V1.0", "V1.3", "V1.0"))
        m.clean_output(self.logs.append)
        self.assertEqual(self.versions(), ("V1.0", "V1.3", "V1.0"))

    def test_legacy_read_only_then_upgrade(self):
        for old, version in (({"files": {}}, "V1.0"),
                             ({"base": {}, "last": {"a.cs": "old"}}, "V1.1")):
            snapshot = Path(m.SNAPSHOT)
            snapshot.write_text(json.dumps(old), encoding="utf-8")
            self.assertEqual(self.versions(), ("V1.0", version, "V1.0"))
            m.preview_hot(str(self.src), "", "", "full", self.logs.append)
            self.assertEqual(snapshot.read_text(encoding="utf-8"), json.dumps(old))
            self.assertFalse(self.out.exists())
        self.assertTrue(self.make(m.make_hot))
        self.assertEqual(self.versions(), ("V1.0", "V1.2", "V1.0"))
        m.undo_make(self.logs.append)
        self.assertEqual(self.versions(), ("V1.0", "V1.1", "V1.0"))

    def test_report_matches_packaging(self):
        self.write(".gitignore", "/Assets/Art/\n/Assets/Art.meta\n/doc/*\n!/doc/cfg/\n"
                   "/doc/cfg/*\n!/doc/cfg/*.xlsx\n*.csproj\n/RootOnly\n**/temp?.txt\n")
        for name in ("Assets/Art/a.csproj", "Assets/Art.meta", "doc/cfg/数值.xlsx",
                     "doc/cfg/a.txt", "doc/b.txt", "other/RootOnly", "RootOnly",
                     "foo/temp2.txt", "temp3.txt", "Library/sub/a", "project.csproj",
                     "tools/skip/x", "skip.txt", "tools/test.dat", "Keep.meta"):
            self.write(name)
        args = str(self.src), r"tools\skip，skip.txt,*.dat", "Assets/Art"
        with patch.object(m, "_md5", side_effect=AssertionError("清单不应计算文件摘要")):
            rows = m.list_ignored(*args)
        self.assertFalse(self.out.exists())
        self.assertIsNone(m.load_state())
        reasons = {r[0]: r[1:] for r in rows}
        self.assertEqual(reasons["Library/"], ("文件夹", "内置", "Library/"))
        self.assertEqual(reasons["project.csproj"], ("文件", ".gitignore", "*.csproj"))
        self.assertEqual(reasons["tools/skip/"], ("文件夹", "额外忽略", "tools/skip"))
        self.assertEqual(set(reasons), {"Library/", "project.csproj", "doc/cfg/a.txt", "doc/b.txt",
                                        "RootOnly", "foo/temp2.txt", "temp3.txt", "tools/skip/",
                                        "skip.txt", "tools/test.dat"})
        self.assertTrue(m.make_base(*args, self.logs.append))
        self.assertEqual(self.output_files(), {".gitignore", "Assets/Art/a.csproj", "Assets/Art.meta",
                                               "doc/cfg/数值.xlsx", "other/RootOnly", "Keep.meta"})

    def test_partial_folder_exception(self):
        self.write(".gitignore", "/Assets/\n")
        for name in ("Assets/Art/a", "Assets/Art.meta", "Assets/b", "Assets/other/c"):
            self.write(name)
        rows = m.list_ignored(str(self.src), "", "Assets/Art")
        self.assertEqual({r[0] for r in rows}, {"Assets/other/", "Assets/b"})
        self.assertTrue(self.make(m.make_base, include="Assets/Art"))
        self.assertEqual(self.output_files(), {".gitignore", "Assets/Art/a", "Assets/Art.meta"})

    def test_new_ignore_never_deletes(self):
        for name in ("Assets/Skip/a", "obj.csproj", "removed"):
            self.write(name)
        self.assertTrue(self.make(m.make_base))
        (self.src / "removed").unlink()
        extra = "Assets/Skip,*.csproj"
        m.preview_hot(str(self.src), extra, "", "full", self.logs.append)
        self.assertEqual([s for s in self.logs if s.startswith("  - ")], ["  - removed"])
        for operation in (m.make_hot, m.make_hot_last):
            self.assertTrue(self.make(operation, extra))
            self.assertEqual(Path(m.PENDING).read_text(encoding="utf-8"), "removed\n")
            m.undo_make(self.logs.append)

    def test_copy_failure_and_undo_first_base(self):
        self.assertTrue(self.make(m.make_base))
        self.write("new.txt")
        with patch.object(m, "_copy_into", return_value=False):
            self.assertFalse(self.make(m.make_hot))
        self.assertEqual(self.versions(), ("V1.0", "V1.0", "V1.0"))
        self.assertIsNone(m.project_state(os.path.dirname(str(self.src))))
        m.undo_make(self.logs.append)
        self.assertIsNone(m.load_state())

    def test_incremental_deletion_does_not_move_base(self):
        self.write("original")
        self.assertTrue(self.make(m.make_base))
        (self.src / "original").unlink()
        self.write("a")
        self.assertTrue(self.make(m.make_hot_last))
        self.assertEqual(m.load_state()["pending"], ["original"])
        self.write("b")
        self.assertTrue(self.make(m.make_hot_last))
        self.assertEqual(m.load_state()["pending"], [])
        self.assertEqual(self.output_files(), {"b"})
        self.assertTrue(self.make(m.make_hot))
        self.assertEqual(self.output_files(), {"a", "b"})
        self.assertEqual(m.load_state()["pending"], ["original"])

    def test_keep_folder_and_cancel(self):
        self.write(".gitignore", "/doc/*\n")
        self.write("doc/Combat/file")
        self.write("doc/second.txt")
        self.assertEqual(list(m.parent_folders("doc/Combat/file")), ["doc/Combat", "doc"])
        self.assertEqual(list(m.parent_folders("doc/Combat/")), ["doc"])
        rules = m.edit_includes("Assets/Art", ["doc/", "doc"])
        self.assertEqual(rules, "Assets/Art,doc")
        m.save_config(dict(include=rules, source=str(self.src)))
        self.assertEqual(m.list_ignored(str(self.src), "", m.load_config()["include"]), [])
        self.assertTrue(self.make(m.make_base, include=rules))
        self.assertIn("doc/Combat/file", self.output_files())
        rules = m.edit_includes(rules, ["doc"], remove=True)
        self.assertEqual(rules, "Assets/Art")
        self.assertEqual(len(m.list_ignored(str(self.src), "", rules)), 2)
        self.assertEqual((self.src / ".gitignore").read_text(encoding="utf-8"), "/doc/*\n")

    def test_parallel_base_and_failed_publish(self):
        for i in range(520):
            self.write("test/%d.txt" % i, str(i))
        self.write("empty", "")
        self.assertTrue(self.make(m.make_base))
        snapshot = m.load_state()
        self.assertEqual(len(snapshot["base"]), 521)
        for name, digest in snapshot["base"].items():
            self.assertEqual(digest, m._md5(self.out / name))
        self.write("empty", "changed")
        with patch.object(m, "save_state", side_effect=OSError("save failed")):
            self.assertFalse(self.make(m.make_hot))
        with patch.object(m, "_md5", side_effect=OSError("read failed")):
            self.assertFalse(self.make(m.make_base))
        self.assertEqual(m.load_state(), snapshot)
        self.assertEqual((self.out / "empty").read_bytes(), b"")
        self.assertEqual(len(self.output_files()), 521)

    def test_legacy_moved_baseline(self):
        self.write("a")
        self.assertTrue(self.make(m.make_base))
        migrated = dict(m.load_state(), latest_version="V1.1", baseline_version="V1.1")
        Path(m.SNAPSHOT).write_text(json.dumps(migrated), encoding="utf-8")
        self.assertFalse(self.make(m.make_hot))
        self.assertEqual(self.output_files(), {"a"})
        self.assertTrue(self.make(m.make_hot_last))
        self.assertTrue(self.make(m.make_base))
        self.assertEqual(self.versions(), ("V2.0", "V2.0", "V2.0"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

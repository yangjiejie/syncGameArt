"""Smoke-test the self-contained Windows client in a new temporary project."""
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from shutil import copy2

def verify(executable):
    with tempfile.TemporaryDirectory(prefix="mygit-test-") as tmp:
        root=Path(tmp)
        source=root/"源工程"
        target=root/"远程工程"
        app=root/"mygit"
        for p in (app,source,target): p.mkdir()
        exe=app/"mygit_client.exe"
        copy2(executable,exe)
        out=app/"输出"
        store=app/"client"
        snap=store/"snapshot.json"
        pend=out/"pendingDelList.txt"
        def load(): return json.loads(snap.read_text(encoding="utf8"))
        def call(*args,fail=False):
            run=subprocess.run([exe,*map(str,args)],cwd=app,capture_output=True,encoding="utf-8",
                               errors="replace",timeout=40,creationflags=subprocess.CREATE_NO_WINDOW)
            if (run.returncode!=0)!=fail:
                raise RuntimeError((args,run.returncode,run.stdout,run.stderr))
            return run.stdout
        def write(name,data="test"):
            p=source/name
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_text(data,encoding="utf8")
        def files():return {x.relative_to(out).as_posix() for x in out.rglob("*") if x.is_file() and x!=pend}
        write("Assets/Art/model.png")
        write("Assets/Art.meta")
        write("Library/ignore")
        write("doc/Combat/entry.txt")
        write("demo.csproj")
        write("Packages/manifest.json")
        write("Packages/private.json")
        write("deep/test.tmp")
        write(".gitignore","*.csproj\n/doc/*\n/Assets/Art/\n/Assets/Art.meta\n/Packages/*\n!/Packages/manifest.json\n")
        write("a","original")
        write("b","")
        call("--base","--source",source,"--include","Assets/Art,doc","--extra","*.tmp")
        assert files()=={"a","b","Assets/Art/model.png","Assets/Art.meta","doc/Combat/entry.txt",
                         "Packages/manifest.json",".gitignore"},files()
        assert load()["base_version"]=="V1.0"
        assert "V1.0" in call("--versions")
        assert "demo.csproj" in call("--ignored")
        initial=snap.read_bytes()
        write("a","new")
        (source/"b").unlink()
        write("c")
        assert "新增 1" in call("--preview","--hot-last")
        assert snap.read_bytes()==initial
        call("--hot","--hot-last")
        assert files()=={"a","c"} and pend.read_text().strip()=="b"
        assert load()["latest_version"]=="V1.1"
        (target/"a").write_text("old")
        (target/"b").write_text("old2")
        call("--apply","--target",target)
        assert (target/"a").read_text()=="new" and not (target/"b").exists() and (target/"c").exists()
        (target/"c").write_text("edited")
        call("--undo","--mode","remote",fail=True)
        assert (target/"c").read_text()=="edited"
        (target/"c").write_text("test")
        call("--undo","--mode","remote")
        assert (target/"a").read_text()=="old" and (target/"b").read_text()=="old2" and not (target/"c").exists()
        write("d")
        call("--hot","--hot-last")
        assert files()=={"d"} and pend.read_text()==""
        write("e")
        call("--hot")
        assert files()=={"a","c","d","e"} and pend.read_text().strip()=="b"
        assert load()["base_version"]=="V1.0" and load()["latest_version"]=="V1.3"
        call("--undo")
        assert load()["latest_version"]=="V1.2"
        call("--base")
        assert load()["base_version"]=="V2.0"
        call("--undo")
        assert load()["base_version"]=="V1.0"
        call("--hot","--extra","a,*.tmp")
        assert "a" not in files() and pend.read_text().strip()=="b"
        (root/"outside").write_text("safe")
        pend.write_text("../outside\n")
        call("--apply","--target",target,fail=True)
        assert (root/"outside").read_text()=="safe"
        before=snap.read_bytes()
        call("--clean")
        assert snap.read_bytes()==before and not files()
        with sqlite3.connect(store/"mygit.db") as db:
            assert db.execute("select count(*) from builds").fetchone()[0]==8
            assert db.execute("select count(*) from files").fetchone()[0]==len(load()["last"])
            assert db.execute("pragma integrity_check").fetchone()[0]=="ok"
        db.close()
        snap.write_text('{"files":{}}')
        assert "V1.0" in call("--versions")
        call("--hot")
        assert load()["latest_version"]=="V1.1"
        call("--undo")
        assert "V1.0" in call("--versions")
        # Switching projects must not apply the previous project's baseline.
        other=root/"另一个工程"
        other.mkdir()
        (other/"a").write_text("other")
        before=snap.read_bytes()
        call("--hot","--source",other,fail=True)
        assert snap.read_bytes()==before
        call("--base","--source",other,"--extra","*.tmp")
        assert files()=={"a"} and load()["base_version"]=="V1.0"
        call("--undo")
        assert Path(load()["source"])==source
        assert "V1.0" in call("--versions")
        # Protect older snapshots whose original base has already been advanced.
        moved=dict(load(),baseline_version="V1.1",latest_version="V1.1")
        snap.write_text(json.dumps(moved),encoding="utf8")
        call("--hot",fail=True)
        assert "对比 V1.1" in call("--preview","--hot-last")
        # A failed publish must not discard the existing output.
        assert files()=={"a"} and (out/"a").read_text()=="other"
        # A v6 application backup only has target and the overwritten files.
        backup=store/"remote_undo"/"latest"
        backup.mkdir(parents=True)
        (backup/"meta.json").write_text(json.dumps({"target":str(target)}))
        (backup/"a").write_text("legacy")
        call("--undo","--mode","remote")
        assert (target/"a").read_text()=="legacy"
        print("PASS: packaging, preview, ignore, restore, versions, SQLite, compatibility, safe paths")
if __name__=="__main__":
    verify(Path(sys.argv[1]).resolve(strict=True))

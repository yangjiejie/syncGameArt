import os, sys, shutil, tempfile
sys.path.insert(0, r"D:\studycode\mygit\client")
import mygit_client as m
base = tempfile.mkdtemp()
src = os.path.join(base, "SCG"); tgt = os.path.join(base, "Remote")
os.makedirs(src); os.makedirs(tgt)
m.ROOT = base; m.OUT = os.path.join(base, "输出")
m.PENDING = os.path.join(m.OUT, "pendingDelList.txt")
m.SNAPSHOT = os.path.join(base, "snapshot.json")
m.CONFIG = os.path.join(base, "config.json")
m.UNDO_DEV = os.path.join(base, "undo"); m.UNDO_REMOTE = os.path.join(base, "remote_undo")
def w(rel, t): p = os.path.join(src, rel); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "w").write(t)
w("Assets/a.cs", "a"); w("Assets/b.cs", "b")
ok = True
def check(c, msg):
    global ok; print(("PASS" if c else "FAIL") + " : " + msg); ok = ok and c
m.make_base(src, "", print)
# 模拟: 底包后输出含全部; 然后新增一个文件, 做热更, 输出应只剩增量
w("Assets/c.cs", "c")
m.make_hot(src, "", print)
files = []
for dp, _, fns in os.walk(m.OUT):
    for fn in fns:
        if fn == "pendingDelList.txt": continue
        files.append(os.path.relpath(os.path.join(dp, fn), m.OUT))
check(len(files) == 1 and files[0].replace(os.sep, "/") == "Assets/c.cs", "热更输出仅为纯增量(1个文件), 不再带底包全量")
check(os.path.exists(m.PENDING), "pendingDelList.txt 仍在")
print("\nRESULT:", "ALL PASS" if ok else "SOME FAILED")
shutil.rmtree(base, ignore_errors=True)

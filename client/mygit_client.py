#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Unity 增量同步工具 (mygit v4)
=============================
只两个主操作, 术语对齐游戏开发:
  [制作底包版本] 第一次/发版用: 打包工程全部有效资源(.meta 算), 输出到 mygit/输出/
  [制作热更版本] 日常用: 打包相对底包(所有累计改动)的文件, 含之前各次热更的内容; 删除的写进 输出/pendingDelList.txt
  [应用包]       远端机器用: 把 输出/ 覆盖进本机工程, 并按 pendingDelList.txt 删除多余文件
  [撤销]         两端都可撤销上一步

把 mygit/输出 整个文件夹同步到远端即可; client/ 是工具内部文件, 不用同步。
"""

import os
import sys
import json
import time
import queue
import shutil
import hashlib
import argparse
import threading
from os.path import join, dirname, exists, abspath, relpath, isdir

# 路径定位: 区分"直接跑 .py" 与 "冻结石化后的 exe"
#   .py 版: 脚本在 mygit/client/, 内部状态也在 client/, 输出到 mygit/输出
#   exe 版:  exe 在 mygit/, 复用 mygit/client/ 作为内部状态目录(保留已有基线), 输出到 mygit/输出
if getattr(sys, "frozen", False):
    _exe_dir = dirname(sys.executable)
    _client = join(_exe_dir, "client")
    if exists(_client):
        HERE = _client
        ROOT = dirname(HERE)            # mygit
    else:
        HERE = _exe_dir
        ROOT = _exe_dir
else:
    HERE = dirname(os.path.abspath(__file__))   # mygit/client
    ROOT = dirname(HERE)                        # mygit
OUT = join(ROOT, "输出")                            # ← 同步给远端的包
PENDING = join(OUT, "pendingDelList.txt")           # 待删除列表(随包走)
SNAPSHOT = join(HERE, "snapshot.json")              # 基线快照(内部)
CONFIG = join(HERE, "config.json")                  # 路径配置(内部)
UNDO_DEV = join(HERE, "undo")                       # 制作侧撤销备份(内部)
UNDO_REMOTE = join(HERE, "remote_undo")             # 远端应用撤销备份(内部)

DEFAULT_SOURCE = r"D:\studycode\SCG"
DEFAULT_TARGET = r"D:\studycode\SCG"
DEFAULT_IGNORE = {"Library", "Temp", "Logs", "obj", "Build", "Builds",
                  ".vs", ".git", "MemoryCaptures", "node_modules", "UserSettings"}
DEFAULT_INCLUDE = "Assets/Art"   # 强制包含(例外): 即使被 .gitignore 忽略也纳入热更同步


# ---------------- 配置 / 状态 ----------------
def load_config():
    cfg = {"source": DEFAULT_SOURCE, "target": DEFAULT_TARGET, "extra": "", "include": DEFAULT_INCLUDE}
    if exists(CONFIG):
        try:
            d = json.load(open(CONFIG, encoding="utf-8"))
            for k in ("source", "target", "extra", "include"):
                if k in d and d[k] is not None:
                    cfg[k] = d[k]
        except Exception:
            pass
    return cfg


def save_config(cfg):
    try:
        json.dump(cfg, open(CONFIG, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    except Exception:
        pass


def load_state():
    if exists(SNAPSHOT):
        try:
            return json.load(open(SNAPSHOT, encoding="utf-8"))
        except Exception:
            pass
    return None


def save_state(base_files, last_files, pending):
    # base_files: 底包基线快照(模式一累计用, 模式二会推进)
    # last_files: 上次热更状态(模式二增量用); 一般为最近一次热更的版本
    # pending: 待删清单
    json.dump({"base": base_files, "last": last_files, "pending": pending},
              open(SNAPSHOT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


# ---------------- 忽略规则 / 扫描 ----------------
def parse_gitignore(source):
    """解析 .gitignore -> (目录名集合, 相对路径前缀集合)。
    目录名: 任意层级匹配, 如 Library / ExportedObj。
    路径前缀: 只忽略该子路径, 如 /Assets/StreamingAssets 不会忽略整个 Assets。
    """
    p = join(source, ".gitignore")
    bare, prefixes = set(), set()
    if not exists(p):
        return bare, prefixes
    try:
        for line in open(p, encoding="utf-8", errors="ignore"):
            s = line.strip()
            if not s or s.startswith("#") or s.startswith("!"):
                continue
            anchored = s.startswith("/")
            if anchored:
                s = s[1:]
            s = s.rstrip("/")
            if not s:
                continue
            if "*" in s:
                head = s.split("/")[0]
                if head and "*" not in head:
                    if anchored or "/" in s:
                        prefixes.add(head)
                    else:
                        bare.add(head)
                continue
            if "/" in s:
                prefixes.add(s.replace("\\", "/"))
            else:
                bare.add(s)
    except OSError:
        pass
    return bare, prefixes


def build_ignore(source, extra, include=None):
    bare = set(DEFAULT_IGNORE)
    prefixes = set()
    b, pfx = parse_gitignore(source)
    bare |= b
    prefixes |= pfx
    bare |= {x.strip() for x in (extra or "").split(",") if x.strip()}
    # 强制包含(例外): 即使命中 gitignore, 这些全路径前缀下的内容也纳入同步
    inc = {x.strip().replace("\\", "/").rstrip("/")
           for x in (include or "").split(",") if x.strip()}
    return bare, prefixes, inc


def _ignore_desc(ignore):
    bare, prefixes, inc = ignore
    s = ", ".join(sorted(bare) + [p + "(子路径)" for p in sorted(prefixes)])
    if inc:
        s += "  |  强制包含(例外): " + ", ".join(sorted(inc))
    return s


def _md5(path, chunk=1 << 20):
    h = hashlib.md5()
    try:
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(chunk), b""):
                h.update(b)
    except OSError:
        return None
    return h.hexdigest()


def _under_include(child, inc):
    """child 是否落在某个强制包含(例外)前缀下。"""
    for p in inc:
        if child == p or child.startswith(p + "/"):
            return True
    return False


def scan_source(source, ignore):
    files = {}
    if not isdir(source):
        return files
    bare, prefixes, inc = ignore
    for dp, dns, fns in os.walk(source):
        rel = relpath(dp, source).replace(os.sep, "/")
        keep = []
        for d in dns:
            child = d if rel == "." else rel + "/" + d
            # 例外优先: 命中也强制保留, 不被 gitignore 剪枝
            if _under_include(child, inc):
                keep.append(d)
                continue
            if d in bare:
                continue
            if child in prefixes:
                continue
            keep.append(d)
        dns[:] = keep
        for fn in fns:
            full = join(dp, fn)
            files[relpath(full, source)] = _md5(full)
    return files


def diff(current, prev_files):
    added = [r for r in current if r not in prev_files]
    modified = [r for r in current if r in prev_files and current[r] != prev_files[r]]
    deleted = [r for r in prev_files if r not in current]
    return added, modified, deleted


def _copy_into(src_root, rel, dst_root, log):
    sp, dp = join(src_root, rel), join(dst_root, rel)
    if rel == "pendingDelList.txt":
        log("SKIP  (保留字) " + rel)
        return False
    try:
        os.makedirs(dirname(dp), exist_ok=True)
        shutil.copy2(sp, dp)
        return True
    except OSError as e:
        log("ERR   " + rel + " : " + str(e))
        return False


def write_pending(pending):
    try:
        os.makedirs(OUT, exist_ok=True)
        with open(PENDING, "w", encoding="utf-8") as f:
            for rel in sorted(set(pending)):
                f.write(rel.replace(os.sep, "/") + "\n")
    except OSError:
        pass


# ---------------- 撤销备份 ----------------
def backup_snapshot():
    try:
        os.makedirs(UNDO_DEV, exist_ok=True)
        if exists(SNAPSHOT):
            shutil.copy2(SNAPSHOT, join(UNDO_DEV, "snapshot.bak"))
    except OSError:
        pass


def undo_make(log):
    bak = join(UNDO_DEV, "snapshot.bak")
    if not exists(bak):
        log("没有可撤销的制作记录。")
        return
    try:
        shutil.copy2(bak, SNAPSHOT)
        log("已撤销上次制作: 基线回到制作前的状态。")
        log("如需修正包内容, 请重新点 [制作热更版本] (会重新覆盖 输出 里的改动)。")
    except OSError as e:
        log("ERR   撤销失败: " + str(e))


def clean_output(log):
    try:
        if exists(OUT):
            shutil.rmtree(OUT)
        os.makedirs(OUT, exist_ok=True)
        write_pending([])  # 同时清空待删清单
        log("已清空输出目录: " + OUT)
        log("输出已干净。需要全量同步请直接点 [制作底包版本]; 想重新产包点 [制作热更版本] 即可。")
    except OSError as e:
        log("ERR   清理失败: " + str(e))


# ---------------- 制作底包 / 热更 ----------------
def make_base(source, extra, include, log):
    if not isdir(source):
        log("工程目录不存在: " + source)
        return
    ign = build_ignore(source, extra, include)
    files = scan_source(source, ign)
    backup_snapshot()
    try:
        if exists(OUT):
            shutil.rmtree(OUT)
        os.makedirs(OUT)
    except OSError as e:
        log("ERR   无法准备输出目录: " + str(e))
        return
    n = 0
    for rel in sorted(files):
        if _copy_into(source, rel, OUT, log):
            n += 1
            log("ADD   " + rel)
    write_pending([])  # 底包不含删除
    save_state(files, files, [])
    log("")
    log("底包制作完成: 共 %d 个有效文件 (已忽略: %s)" % (n, _ignore_desc(ign)))
    log("输出目录: " + OUT)
    log("→ 把整个 [输出] 文件夹同步到远端工程(覆盖)即可, 之后可点 [制作热更版本] 做日常增量。")


def _load_refs():
    """返回 (base, last) 两个基线引用; 兼容旧版只有 files 键的快照。"""
    state = load_state()
    if not state:
        return None, None
    base = state.get("base")
    last = state.get("last")
    if base is None and "files" in state:   # 旧版兼容: files 同时充当 base/last
        base = last = state["files"]
    return base, last


def make_hot(source, extra, include, log):
    """模式一(累计自底包): 输出相对底包基线的全部改动; 底包基线保持不变(会越攒越大),
    但会把 '上次热更' 引用推进到本次, 以便模式二能正确计算增量。"""
    base, _ = _load_refs()
    if base is None:
        log("还没有底包记录, 请先点 [制作底包版本] 让基线对齐。")
        return
    if not isdir(source):
        log("工程目录不存在: " + source)
        return
    ign = build_ignore(source, extra, include)
    cur = scan_source(source, ign)

    # 热更 = 相对底包基线的【累计】差异: 输出含所有相对底包有改动的文件
    changed = [r for r in cur if r not in base or cur[r] != base[r]]   # 新增/修改(累计)
    deleted = [r for r in base if r not in cur]                        # 删除(累计, 相对底包)

    backup_snapshot()
    try:
        if exists(OUT):
            shutil.rmtree(OUT)
        os.makedirs(OUT)
    except OSError as e:
        log("ERR   无法准备输出目录: " + str(e))
        return

    n = 0
    for rel in sorted(changed):
        if _copy_into(source, rel, OUT, log):
            n += 1
            log(("ADD   " if rel not in base else "UPD   ") + rel)
    pending = sorted(deleted)
    for rel in pending:
        log("DEL   " + rel)
    write_pending(pending)
    save_state(base, cur, pending)   # 底包基线不变, 仅把 last 推进到本次
    log("")
    log("热更制作完成(累计自底包): 新增/更新 %d 个文件, 删除 %d 个 (见 pendingDelList.txt)" % (n, len(deleted)))
    log("输出目录: " + OUT)
    log("→ 输出含底包外的全部累计改动; 若想让拷贝更小, 可用 [制作热更版本(上次增量)] 推进基线。")


def make_hot_last(source, extra, include, log):
    """模式二(上次增量): 只输出相对'上一次热更'的增量(拷贝内容小),
    并且把底包基线也推进到本次版本 —— 之后选模式一也不会无限增大。"""
    _, last = _load_refs()
    if last is None:
        log("还没有底包记录, 请先点 [制作底包版本] 让基线对齐。")
        return
    if not isdir(source):
        log("工程目录不存在: " + source)
        return
    ign = build_ignore(source, extra, include)
    cur = scan_source(source, ign)

    changed = [r for r in cur if r not in last or cur[r] != last[r]]   # 新增/修改(相对上次热更)
    deleted = [r for r in last if r not in cur]                        # 删除(相对上次热更)

    backup_snapshot()
    try:
        if exists(OUT):
            shutil.rmtree(OUT)
        os.makedirs(OUT)
    except OSError as e:
        log("ERR   无法准备输出目录: " + str(e))
        return

    n = 0
    for rel in sorted(changed):
        if _copy_into(source, rel, OUT, log):
            n += 1
            log(("ADD   " if rel not in last else "UPD   ") + rel)
    pending = sorted(deleted)
    for rel in pending:
        log("DEL   " + rel)
    write_pending(pending)
    save_state(cur, cur, pending)   # 底包基线 & 上次热更 都推进到本次版本
    log("")
    log("热更制作完成(上次增量, 已推进基线): 新增/更新 %d 个文件, 删除 %d 个 (见 pendingDelList.txt)" % (n, len(deleted)))
    log("输出目录: " + OUT)
    log("→ 本次仅含相对上一次热更的增量(体积小); 底包基线已推进到本次, 之后模式一也只算本次之后的改动。")


def preview_hot(source, extra, include, mode, log):
    base, last = _load_refs()
    ref = last if mode == "incremental" else base
    if ref is None:
        log("还没有底包记录, 请先点 [制作底包版本]。")
        return
    if not isdir(source):
        log("工程目录不存在: " + source)
        return
    cur = scan_source(source, build_ignore(source, extra, include))
    added = [r for r in cur if r not in ref]
    modified = [r for r in cur if r in ref and cur[r] != ref[r]]
    deleted = [r for r in ref if r not in cur]
    tag = "上次增量" if mode == "incremental" else "累计自底包"
    refname = "上次热更" if mode == "incremental" else "底包"
    log("与%s相比(%s): 新增 %d, 修改 %d, 删除 %d" % (refname, tag, len(added), len(modified), len(deleted)))
    for r in added[:80]:
        log("  + " + r)
    for r in modified[:80]:
        log("  ~ " + r)
    for r in deleted[:80]:
        log("  - " + r)
    if len(added) + len(modified) + len(deleted) > 240:
        log("  ... (仅显示前 240 项)")


# ---------------- 远端: 应用包 ----------------
def apply_remote(target, log):
    if not isdir(OUT):
        log("未找到包目录: " + OUT)
        return
    if not isdir(target):
        log("工程目录不存在: " + target)
        return
    undo = join(UNDO_REMOTE, "latest")
    try:
        if exists(undo):
            shutil.rmtree(undo)
        os.makedirs(undo, exist_ok=True)
        json.dump({"target": target}, open(join(undo, "meta.json"), "w", encoding="utf-8"))
    except OSError as e:
        log("ERR   备份目录创建失败: " + str(e))
        return

    def _backup(dst):
        b = join(undo, relpath(dst, target))
        try:
            os.makedirs(dirname(b), exist_ok=True)
            shutil.copy2(dst, b)
            return True
        except OSError:
            return False

    n = 0
    for dp, _, fns in os.walk(OUT):
        for fn in fns:
            src = join(dp, fn)
            rel = relpath(src, OUT)
            if rel == "pendingDelList.txt":
                continue
            dst = join(target, rel)
            if exists(dst):
                _backup(dst)
            try:
                os.makedirs(dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                n += 1
                log("覆盖  " + rel)
            except OSError as e:
                log("ERR   " + rel + " : " + str(e))

    d = 0
    if exists(PENDING):
        for line in open(PENDING, encoding="utf-8"):
            rel = line.strip()
            if not rel:
                continue
            dst = join(target, rel)
            if not exists(dst):
                log("跳过  (已不存在) " + rel)
                continue
            if _backup(dst):
                try:
                    os.remove(dst)
                    d += 1
                    log("删除  " + rel)
                except OSError as e:
                    log("ERR   " + rel + " : " + str(e))
    log("")
    log("应用完成: 覆盖 %d 个文件, 删除 %d 个多余文件 (已备份, 可撤销)。" % (n, d))


def undo_remote(log):
    undo = join(UNDO_REMOTE, "latest")
    meta = join(undo, "meta.json")
    if not exists(meta):
        log("没有可撤销的应用记录。")
        return
    try:
        target = json.load(open(meta, encoding="utf-8"))["target"]
    except Exception:
        log("ERR   撤销信息读取失败。")
        return
    n = 0
    for dp, _, fns in os.walk(undo):
        for fn in fns:
            if fn == "meta.json":
                continue
            src = join(dp, fn)
            rel = relpath(src, undo)
            dst = join(target, rel)
            try:
                os.makedirs(dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                n += 1
                log("恢复  " + rel)
            except OSError as e:
                log("ERR   " + rel + " : " + str(e))
    log("撤销完成: 已恢复 %d 个文件到制作应用前的状态。" % n)


# ---------------- 命令行 ----------------
def open_output(log):
    try:
        os.startfile(OUT)
        log("已打开输出目录: " + OUT)
    except Exception as e:
        log("ERR   打开输出目录失败: " + str(e))


def run_cli(a):
    cfg = load_config()
    source = a.source or cfg["source"]
    target = a.target or cfg["target"]
    extra = a.extra if a.extra is not None else cfg["extra"]
    include = a.include if a.include is not None else cfg["include"]
    save_config({"source": source, "target": target, "extra": extra, "include": include})
    if a.base:
        make_base(source, extra, include, print)
    elif a.hot:
        if a.hot_last:
            make_hot_last(source, extra, include, print)
        else:
            make_hot(source, extra, include, print)
    elif a.clean:
        clean_output(print)
    elif a.preview:
        preview_hot(source, extra, include,
                   "incremental" if a.hot_last else "cumulative", print)
    elif a.apply:
        apply_remote(target, print)
    elif a.undo:
        if a.mode == "remote":
            undo_remote(print)
        else:
            undo_make(print)
    elif a.open:
        open_output(print)
    else:
        print("无操作。可用: --base / --hot [--hot-last] / --preview [--hot-last] / --apply / --undo [--mode remote] / --open")


def run_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, scrolledtext

    cfg = load_config()
    root = tk.Tk()
    root.title("Unity 增量同步工具 (mygit)")
    root.geometry("880x620")

    # 底部: 状态栏 + 动画进度条 (耗时操作时显示"正在运行中")
    status_v = tk.StringVar(value="就绪")
    ttk.Label(root, textvariable=status_v, anchor="w").pack(side="bottom", fill="x", padx=12, pady=(0, 4))
    bar = ttk.Progressbar(root, mode="indeterminate")
    bar.pack(side="bottom", fill="x", padx=8, pady=(0, 2))

    nb = ttk.Notebook(root)
    nb.pack(fill="both", expand=True, padx=8, pady=8)

    # ============ 页1: 开发机 - 制作包 ============
    f1 = ttk.Frame(nb)
    nb.add(f1, text="① 制作包 (开发机)")
    ttk.Label(f1, text="Unity 工程目录:").grid(row=0, column=0, sticky="w", pady=3)
    src_v = tk.StringVar(value=cfg["source"])
    ttk.Entry(f1, textvariable=src_v, width=70).grid(row=0, column=1, sticky="ew")
    ttk.Button(f1, text="浏览", command=lambda: src_v.set(filedialog.askdirectory(initialdir=src_v.get()))).grid(row=0, column=2, padx=4)
    ttk.Label(f1, text="额外忽略目录(可选, 逗号分隔):").grid(row=1, column=0, sticky="w", pady=3)
    ign_v = tk.StringVar(value=cfg["extra"])
    ttk.Entry(f1, textvariable=ign_v, width=70).grid(row=1, column=1, sticky="ew")
    ttk.Label(f1, text="强制包含(例外, 即使被 .gitignore 忽略):").grid(row=2, column=0, sticky="w", pady=3)
    inc_v = tk.StringVar(value=cfg["include"])
    ttk.Entry(f1, textvariable=inc_v, width=70).grid(row=2, column=1, sticky="ew")

    box = ttk.LabelFrame(f1, text="选择要制作的版本")
    box.grid(row=3, column=0, columnspan=3, sticky="ew", pady=6)

    log1 = scrolledtext.ScrolledText(f1, height=22)
    log1.grid(row=5, column=0, columnspan=3, sticky="nsew", pady=4)

    def L1(s):
        log1.insert("end", s + "\n")
        log1.see("end")

    def remember():
        save_config({"source": src_v.get(), "target": tgt_v.get(),
                     "extra": ign_v.get(), "include": inc_v.get()})

    def do_base():
        if messagebox.askyesno("制作底包版本", "将打包工程全部有效资源到 mygit\\输出\\n(第一次用/发版用, 较耗时)。继续?"):
            log1.delete("1.0", "end")
            remember()
            run_task("正在制作底包版本(全部资源)", lambda lg: make_base(src_v.get(), ign_v.get(), inc_v.get(), lg), L1)

    def do_hot():
        log1.delete("1.0", "end")
        remember()
        run_task("正在制作热更版本(累计自底包)", lambda lg: make_hot(src_v.get(), ign_v.get(), inc_v.get(), lg), L1)

    def do_hot_last():
        log1.delete("1.0", "end")
        remember()
        run_task("正在制作热更版本(上次增量)", lambda lg: make_hot_last(src_v.get(), ign_v.get(), inc_v.get(), lg), L1)

    def do_prev():
        log1.delete("1.0", "end")
        run_task("正在预览改动(累计自底包)", lambda lg: preview_hot(src_v.get(), ign_v.get(), inc_v.get(), "cumulative", lg), L1)

    def do_undo1():
        if messagebox.askyesno("撤销", "撤销上次制作(基线回到制作前)?"):
            log1.delete("1.0", "end")
            run_task("正在撤销上次制作", lambda lg: undo_make(lg), L1)

    base_btn = ttk.Button(box, text="制作底包版本 (第一次/发版用: 全部资源)", command=do_base, width=46)
    base_btn.grid(row=0, column=0, padx=6, pady=5, sticky="w")
    hot_btn = ttk.Button(box, text="制作热更版本 (累计自底包)", command=do_hot, width=46)
    hot_btn.grid(row=1, column=0, padx=6, pady=5, sticky="w")
    hot_last_btn = ttk.Button(box, text="制作热更版本 (上次增量, 推进基线)", command=do_hot_last, width=46)
    hot_last_btn.grid(row=2, column=0, padx=6, pady=5, sticky="w")
    prev_btn = ttk.Button(box, text="预览改动", command=do_prev, width=20)
    prev_btn.grid(row=3, column=0, padx=6, pady=2, sticky="w")
    undo1_btn = ttk.Button(box, text="撤销上次制作", command=do_undo1, width=20)
    undo1_btn.grid(row=3, column=1, padx=6, pady=2, sticky="w")

    def do_clean():
        if messagebox.askyesno("清理输出目录", "将清空 mygit\\输出\\ 下的全部内容(含 pendingDelList.txt), 不影响基线快照。继续?"):
            log1.delete("1.0", "end")
            run_task("正在清理输出目录", lambda lg: clean_output(lg), L1)

    clean_btn = ttk.Button(box, text="清理输出目录", command=do_clean, width=20)
    clean_btn.grid(row=4, column=0, padx=6, pady=2, sticky="w")

    def do_open():
        open_output(L1)

    open_btn = ttk.Button(box, text="打开输出目录", command=do_open, width=20)
    open_btn.grid(row=4, column=1, padx=6, pady=2, sticky="w")

    ttk.Label(box, text="累计自底包=含底包外全部改动(会随改动增大); 上次增量=仅本次相对上次的改动(体积小)并把基线推进到本次",
              foreground="#555").grid(row=5, column=0, columnspan=2, sticky="w", padx=6, pady=(4, 2))

    ttk.Label(f1, text="包输出在 mygit\\输出\\ , 把它整个同步到远端机器即可; 删除清单在 输出\\pendingDelList.txt; 点[打开输出目录]可直接跳转").grid(row=4, column=0, columnspan=3, sticky="w")
    f1.columnconfigure(1, weight=1)
    f1.rowconfigure(5, weight=1)

    # ============ 页2: 远端机 - 应用包 ============
    f2 = ttk.Frame(nb)
    nb.add(f2, text="② 应用包 (远端机)")
    ttk.Label(f2, text="本机 Unity 工程目录:").grid(row=0, column=0, sticky="w", pady=3)
    tgt_v = tk.StringVar(value=cfg["target"])
    ttk.Entry(f2, textvariable=tgt_v, width=70).grid(row=0, column=1, sticky="ew")
    ttk.Button(f2, text="浏览", command=lambda: tgt_v.set(filedialog.askdirectory(initialdir=tgt_v.get()))).grid(row=0, column=2, padx=4)

    box2 = ttk.LabelFrame(f2, text="应用制作好的包")
    box2.grid(row=1, column=0, columnspan=3, sticky="ew", pady=6)

    log2 = scrolledtext.ScrolledText(f2, height=22)
    log2.grid(row=3, column=0, columnspan=3, sticky="nsew", pady=4)

    def L2(s):
        log2.insert("end", s + "\n")
        log2.see("end")

    def do_apply():
        if messagebox.askyesno("应用包", "把 mygit\\输出 覆盖进本机工程, 并按 pendingDelList.txt 删除多余文件?\\n(覆盖/删除前自动备份, 可撤销)"):
            log2.delete("1.0", "end")
            remember()
            run_task("正在应用包(覆盖+删除)", lambda lg: apply_remote(tgt_v.get(), lg), L2)

    def do_undo2():
        if messagebox.askyesno("撤销", "恢复上次应用前被覆盖/删除的文件?"):
            log2.delete("1.0", "end")
            run_task("正在撤销上次应用", lambda lg: undo_remote(lg), L2)

    apply_btn = ttk.Button(box2, text="应用包 (覆盖 + 删除多余文件)", command=do_apply, width=44)
    apply_btn.grid(row=0, column=0, padx=6, pady=5, sticky="w")
    undo2_btn = ttk.Button(box2, text="撤销上次应用", command=do_undo2, width=44)
    undo2_btn.grid(row=1, column=0, padx=6, pady=5, sticky="w")
    ttk.Label(f2, text="先把开发机传来的 mygit\\输出 文件夹放到本工具旁边, 再点应用。").grid(row=2, column=0, columnspan=3, sticky="w")
    f2.columnconfigure(1, weight=1)
    f2.rowconfigure(3, weight=1)

    # ============ 后台执行: 动画进度条 + 状态栏, 界面不再卡死 ============
    busy = {"flag": False}
    all_btns = [base_btn, hot_btn, hot_last_btn, prev_btn, undo1_btn, clean_btn, open_btn, apply_btn, undo2_btn]

    def set_busy_state(running):
        st = "disabled" if running else "normal"
        for b in all_btns:
            b.config(state=st)

    def run_task(title, task, logfn):
        if busy["flag"]:
            return
        busy["flag"] = True
        set_busy_state(True)
        bar.start(12)
        t0 = time.time()
        q = queue.Queue()

        def worker():
            try:
                task(lambda s: q.put(str(s)))
            except Exception as e:
                q.put("ERR   " + repr(e))
            q.put(None)  # 结束标记

        threading.Thread(target=worker, daemon=True).start()

        def pump():
            done = False
            try:
                while True:
                    item = q.get_nowait()
                    if item is None:
                        done = True
                        break
                    logfn(item)
            except queue.Empty:
                pass
            if done:
                bar.stop()
                set_busy_state(False)
                busy["flag"] = False
                status_v.set("%s完成, 用时 %.1f 秒" % (title[2:], time.time() - t0))
            else:
                status_v.set("%s... 已用时 %.0f 秒 (执行中, 请勿关闭窗口)" % (title, time.time() - t0))
                root.after(150, pump)

        pump()

    root.mainloop()


def main():
    # 窗口模式(--windowed)下 sys.stdout/stderr 为 None, 重定向避免 print 报错(CLI 调用也留痕)
    if sys.stdout is None:
        try:
            logp = os.path.join(os.path.dirname(sys.executable), "mygit_cli.log")
            sys.stdout = open(logp, "a", encoding="utf-8")
            sys.stderr = sys.stdout
        except OSError:
            sys.stdout = open(os.devnull, "w")
            sys.stderr = sys.stdout

    p = argparse.ArgumentParser(description="Unity 增量同步工具 (mygit v4)")
    p.add_argument("--base", action="store_true", help="制作底包版本(全部资源)")
    p.add_argument("--hot", action="store_true", help="制作热更版本(相对底包累计, 默认)")
    p.add_argument("--clean", action="store_true", help="清理输出目录(不影响基线)")
    p.add_argument("--preview", action="store_true", help="预览改动")
    p.add_argument("--apply", action="store_true", help="远端应用包(覆盖+删除)")
    p.add_argument("--undo", action="store_true", help="撤销上次操作(--mode remote 为远端撤销)")
    p.add_argument("--mode", choices=["dev", "remote"], help="undo 时区分制作侧/远端侧")
    p.add_argument("--hot-last", action="store_true", help="配合 --hot/--preview: 改为'相对上次热更的增量'模式(并推进基线)")
    p.add_argument("--open", action="store_true", help="打开输出目录(资源管理器)")
    p.add_argument("--source")
    p.add_argument("--target")
    p.add_argument("--extra", help="额外忽略目录(逗号分隔)")
    p.add_argument("--include", help="强制包含(例外)目录, 即使被 .gitignore 忽略也纳入同步, 逗号分隔, 全路径; 默认 Assets/Art")
    a = p.parse_args()
    if any([a.base, a.hot, a.preview, a.apply, a.undo, a.open]):
        run_cli(a)
    else:
        try:
            run_gui()
        except Exception as e:
            print("无法启动 GUI (%s)。可用命令行: --base / --hot / --preview / --apply / --undo / --open" % e)


if __name__ == "__main__":
    main()

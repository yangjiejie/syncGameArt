#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Unity 增量同步工具 (mygit v6)
=============================
只两个主操作, 术语对齐游戏开发:
  [制作底包版本] 第一次/发版用: 打包工程全部有效资源(.meta 算), 输出到 mygit/输出/
  [全量热更]     以底包为对比版本
  [增量热更]     以上一次成功制作为对比版本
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
import fnmatch
import hashlib
import argparse
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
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
MAX_WORKERS = min(8, os.cpu_count() or 2)


# ---------------- 配置 / 状态 ----------------
def load_config():
    cfg = {"source": DEFAULT_SOURCE, "target": DEFAULT_TARGET, "extra": "", "include": DEFAULT_INCLUDE}
    if exists(CONFIG):
        try:
            with open(CONFIG, encoding="utf-8") as f:
                d = json.load(f)
            for k in ("source", "target", "extra", "include"):
                if k in d and d[k] is not None:
                    cfg[k] = d[k]
        except Exception:
            pass
    return cfg


def save_config(cfg):
    tmp = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=dirname(CONFIG), delete=False)
    try:
        with tmp as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp.name, CONFIG)
    finally:
        if exists(tmp.name):
            os.remove(tmp.name)


def _project_key(source):
    return os.path.normcase(abspath(source))


def load_state():
    """旧快照在内存中起编，不因查看版本而改动文件。"""
    if not exists(SNAPSHOT):
        return None
    with open(SNAPSHOT, encoding="utf-8") as f:
        state = json.load(f)
    if not isinstance(state, dict):
        raise ValueError("快照格式无效")
    if "base" not in state and "files" in state:
        state["base"] = state["files"]
    state.setdefault("last", state.get("base"))
    if not all(isinstance(state.get(k), dict) for k in ("base", "last")):
        raise ValueError("快照缺少有效的 base 或 last，无法确认版本")
    if "base_version" not in state:
        state.update(base_version="V1.0", baseline_version="V1.0", legacy_base=True,
                     latest_version="V1.0" if state["base"] == state["last"] else "V1.1")
    if not all(isinstance(state.get(k), str) for k in ("base_version", "latest_version", "baseline_version")):
        raise ValueError("快照版本信息不完整")
    if "source" not in state and exists(CONFIG):
        state["source"] = load_config()["source"]
    return state


def project_state(source):
    state = load_state()
    if state and state.get("source") and _project_key(state["source"]) != _project_key(source):
        return None
    return state


def next_versions(state, mode):
    """仅重做底包时更换 base。两种热更都只推进 last。"""
    major, minor = 0, 0
    if state:
        major, minor = map(int, state["latest_version"][1:].split("."))
    if mode == "base":
        version = "V%d.0" % (major + 1)
        return dict(base_version=version, latest_version=version, baseline_version=version)
    version = "V%d.%d" % (major, minor + 1)
    return dict(base_version=state["base_version"], latest_version=version,
                baseline_version=state["baseline_version"],
                legacy_base=state.get("legacy_base", False))


def version_desc(state):
    if not state:
        return "尚未制作底包"
    return "底包版本 %s    最新版本 %s%s" % (
        state["base_version"], state["latest_version"],
        "    （旧快照起编）" if state.get("legacy_base") else "")


def save_state(source, base_files, last_files, pending, versions):
    data = dict(source=source, base=base_files, last=last_files, pending=pending, **versions)
    # 写完后再替换旧文件，避免中途中断留下半个版本。
    tmp = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=dirname(SNAPSHOT), delete=False)
    try:
        with tmp as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        backup_snapshot(source)
        os.replace(tmp.name, SNAPSHOT)
    finally:
        if exists(tmp.name):
            os.remove(tmp.name)


# ---------------- 忽略规则 / 扫描 ----------------
def _entries(text):
    for part in (text or "").replace("，", ",").split(","):
        part = part.strip().replace("\\", "/")
        if part.startswith("./"):
            part = part[2:]
        if part:
            yield part


def edit_includes(text, paths, remove=False):
    """保留已有规则的顺序。界面中的尾随 / 不写入配置。"""
    entries = {os.path.normcase(p.strip("/")): p.strip("/") for p in _entries(text) if p.strip("/")}
    for path in paths:
        path = path.replace("\\", "/").strip("/")
        if not path or "," in path or "，" in path:
            raise ValueError("保留路径不能为空或含有逗号。")
        key = os.path.normcase(path)
        if remove:
            entries.pop(key, None)
        else:
            entries[key] = path
    return ",".join(entries.values())


def parent_folders(path):
    path = path.rstrip("/")
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path


def _match_parts(pattern, parts):
    """按路径段匹配，普通 * 不跨目录，** 可以跨目录。"""
    for i, token in enumerate(pattern):
        if token == "**":
            if i == len(pattern) - 1:
                return len(parts) > i
            return any(_match_parts(pattern[i + 1:], parts[j:]) for j in range(i, len(parts) + 1))
        if i >= len(parts) or not fnmatch.fnmatch(parts[i], token):
            return False
    return len(parts) == len(pattern)


class IgnoreRules:
    def __init__(self, source, extra, include):
        self.rules = []
        self.include = {os.path.normcase(p.strip("/")).replace("\\", "/")
                        for p in _entries(include) if p.strip("/")}
        path = join(source, ".gitignore")
        if exists(path):
            with open(path, encoding="utf-8-sig", errors="replace") as f:
                for line in f:
                    rule = line.strip()
                    if rule and not rule.startswith("#"):
                        self.add(".gitignore", rule)
        for name in sorted(DEFAULT_IGNORE):
            self.add("内置", name + "/")
        for rule in _entries(extra):
            self.add("额外忽略", rule)

    def add(self, origin, rule):
        negate = origin == ".gitignore" and rule.startswith("!")
        pattern = rule[1:] if negate else rule
        if pattern.startswith(("\\!", "\\#")):
            pattern = pattern[1:]
        pattern = pattern.rstrip("/")
        if not pattern:
            return
        anchored = "/" in pattern
        parts = tuple(pattern.lstrip("/").split("/"))
        self.rules.append((parts, anchored, rule.endswith("/"), negate, (origin, rule)))

    def included(self, path):
        path = os.path.normcase(path).replace("\\", "/")
        return any(path == p or path.startswith(p + "/") or path == p + ".meta"
                   for p in self.include)

    def contains_include(self, path):
        parent = os.path.normcase(path).replace("\\", "/") + "/"
        return any(p.startswith(parent) for p in self.include)

    def reason(self, path, is_dir, inherited=None):
        if not is_dir and os.path.normcase(path) == os.path.normcase("pendingDelList.txt"):
            return "内置", "保留的删除清单"
        if self.included(path):
            return None
        if inherited:
            return inherited
        parts = path.split("/")
        name = parts[-1]
        for pattern, anchored, dirs_only, negate, reason in reversed(self.rules):
            if dirs_only and not is_dir:
                continue
            if (_match_parts(pattern, parts) if anchored else fnmatch.fnmatch(name, pattern[0])):
                return None if negate else reason
        return None

    def ignores_file(self, rel):
        """旧快照中的路径也按当前规则过滤，忽略项不进入删除清单。"""
        path = rel.replace("\\", "/")
        if self.included(path):
            return False
        parts = path.split("/")
        return any(self.reason("/".join(parts[:i]), True) for i in range(1, len(parts))) or bool(
            self.reason(path, False))


def build_ignore(source, extra, include=None):
    return IgnoreRules(source, extra, include)


def _md5(path, dest=None, chunk=1 << 20):
    """底包直接把同一块数据写入包并计算摘要，避免重读源文件。"""
    h = hashlib.md5()
    with open(path, "rb") as src, (open(dest, "wb") if dest else nullcontext()) as out:
        for data in iter(lambda: src.read(chunk), b""):
            h.update(data)
            if out:
                out.write(data)
    if dest:
        shutil.copystat(path, dest)
    return h.hexdigest()


def _walk_files(source, ignore, ignored=None, cancelled=None):
    """制作、预览与清单共用筛选逻辑。整目录被排除时只列一项。"""
    if not isdir(source):
        raise NotADirectoryError("工程目录不存在 " + source)

    def fail(error):
        raise error  # 不能把没权限读取的目录误报为已删除

    inherited = {}
    for dp, dns, fns in os.walk(source, onerror=fail):
        if cancelled and cancelled():
            return
        rel = relpath(dp, source).replace(os.sep, "/")
        prefix = "" if rel == "." else rel + "/"
        parent = inherited.pop(rel, None)
        keep = []
        for d in dns:
            child = prefix + d
            reason = ignore.reason(child, True, parent)
            if reason:
                if not ignore.contains_include(child):
                    if ignored is not None:
                        ignored.append((child + "/", "文件夹", *reason))
                    continue
                # 只往下查找强制包含的路径，仍然排除同级的其他内容。
                inherited[child] = reason
            keep.append(d)
        dns[:] = keep
        for fn in fns:
            path = prefix + fn
            reason = ignore.reason(path, False, parent)
            if reason:
                if ignored is not None:
                    ignored.append((path, "文件", *reason))
            else:
                yield path.replace("/", os.sep)


def list_ignored(source, extra, include, cancelled=None):
    rows = []
    for _ in _walk_files(source, build_ignore(source, extra, include), rows, cancelled):
        pass  # 只查看路径，不读文件内容、不计算 MD5
    return sorted(rows, key=lambda r: (r[1] != "文件夹", r[0].casefold()))


def scan_source(source, ignore, dest=None, log=None):
    paths = list(_walk_files(source, ignore))
    if dest:
        for folder in {dirname(rel) for rel in paths}:
            os.makedirs(join(dest, folder), exist_ok=True)

    def process(rel):
        return _md5(join(source, rel), join(dest, rel) if dest else None)

    total = len(paths)
    workers = min(MAX_WORKERS, max(1, total))
    action = "底包复制与校验" if dest else "文件校验"
    files = {}
    if log:
        log("%s · %d 个文件 · %d 个工作线程" % (action, total, workers))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # 分批提交，限制大工程的任务队列。由调度线程统一更新快照和日志。
        for start in range(0, total, 512):
            batch = paths[start:start + 512]
            files.update(zip(batch, pool.map(process, batch)))
            if log:
                log("%s  %d / %d  (%.0f%%)" % (action, len(files), total, 100 * len(files) / total))
    return files


def diff(current, prev_files, ignore):
    added = [r for r in current if r not in prev_files]
    modified = [r for r in current if r in prev_files and current[r] != prev_files[r]]
    deleted = [r for r in prev_files if r not in current and not ignore.ignores_file(r)]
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


def write_pending(pending, output=None):
    output = output or OUT
    os.makedirs(output, exist_ok=True)
    with open(join(output, "pendingDelList.txt"), "w", encoding="utf-8") as f:
        for rel in sorted(set(pending)):
            f.write(rel.replace(os.sep, "/") + "\n")


# ---------------- 撤销备份 ----------------
def backup_snapshot(source):
    os.makedirs(UNDO_DEV, exist_ok=True)
    bak = join(UNDO_DEV, "snapshot.bak")
    if exists(SNAPSHOT):
        if exists(CONFIG) and _project_key(load_config()["source"]) != _project_key(source):
            # 跨工程重制时也为旧版快照保留原路径，撤销后不能套用到新工程。
            previous = load_state()
            with open(bak, "w", encoding="utf-8") as f:
                json.dump(previous, f, ensure_ascii=False, indent=2)
        else:
            shutil.copy2(SNAPSHOT, bak)
    else:
        # 首次制作也可以回到未制作状态。
        with open(bak, "w", encoding="utf-8") as f:
            f.write("null")


def undo_make(log):
    bak = join(UNDO_DEV, "snapshot.bak")
    if not exists(bak):
        log("没有可撤销的制作记录。")
        return
    try:
        with open(bak, encoding="utf-8") as f:
            previous = json.load(f)
        if previous is None:
            if exists(SNAPSHOT):
                os.remove(SNAPSHOT)
        else:
            shutil.copy2(bak, SNAPSHOT)
        log("已撤销上次制作，版本和基线已恢复。")
        log(version_desc(load_state()))
        log("输出仍保留上次的包，如需更新请重新制作。")
    except (OSError, ValueError) as e:
        log("ERR   撤销失败: " + str(e))


def clean_output(log):
    try:
        if exists(OUT):
            shutil.rmtree(OUT)
        os.makedirs(OUT, exist_ok=True)
        write_pending([])  # 同时清空待删清单
        log("已清空输出目录: " + OUT)
        log("原有版本记录已保留，可重新制作底包、全量热更或增量热更。")
    except OSError as e:
        log("ERR   清理失败: " + str(e))


# ---------------- 制作底包 / 热更 ----------------
def make_base(source, extra, include, log):
    return _make_package(source, extra, include, "base", log)


def make_hot(source, extra, include, log):
    return _make_package(source, extra, include, "full", log)


def make_hot_last(source, extra, include, log):
    return _make_package(source, extra, include, "incremental", log)


def _hot_reference(state, mode):
    if mode == "incremental":
        return "增量热更", state["last"], state["latest_version"]
    if state["baseline_version"] != state["base_version"]:
        # v5 的“上次增量”可能已经用新内容覆盖了原底包记录。
        raise ValueError("旧版已推进基线，缺少原底包的文件记录。请重新制作底包后再使用全量热更。")
    return "全量热更", state["base"], state["base_version"]


def _publish(stage, source, base, cur, pending, versions, log):
    """临时目录中完成全部复制后再切换。失败时保留原包和原版本。"""
    previous = stage + ".previous"
    if exists(OUT):
        os.rename(OUT, previous)
    try:
        os.rename(stage, OUT)
        try:
            save_state(abspath(source), base, cur, pending, versions)
        except Exception:
            os.rename(OUT, stage)
            raise
    except Exception:
        if exists(previous):
            os.rename(previous, OUT)
        raise
    if exists(previous):
        try:
            shutil.rmtree(previous)
        except OSError as e:
            log("旧输出清理失败，备份仍在 %s  %s" % (previous, e))


def _make_package(source, extra, include, mode, log):
    stage = None
    try:
        state = project_state(source)
        if not state and mode != "base":
            log("ERR   当前工程还没有底包记录，请先制作底包。")
            return False
        if not isdir(source):
            log("ERR   工程目录不存在: " + source)
            return False
        versions = next_versions(state, mode)
        rules = build_ignore(source, extra, include)
        stage = tempfile.mkdtemp(prefix=".mygit-package-", dir=dirname(OUT))
        if mode == "base":
            cur = scan_source(source, rules, dest=stage, log=log)
            added, modified, pending = list(cur), [], []
            label = "底包"
            base = cur
        else:
            label, ref, version = _hot_reference(state, mode)
            log("%s · 对比 %s" % (label, version))
            cur = scan_source(source, rules, log=log)
            added, modified, pending = diff(cur, ref, rules)
            base = state["base"]
            for tag, paths in (("ADD   ", added), ("UPD   ", modified)):
                for rel in sorted(paths):
                    if not _copy_into(source, rel, stage, log):
                        log("ERR   制作中止，已保留原输出和版本。")
                        return False
                    log(tag + rel)
        pending.sort()
        for rel in pending:
            log("DEL   " + rel)
        write_pending(pending, stage)
        _publish(stage, source, base, cur, pending, versions, log)
    except (OSError, ValueError) as e:
        log("ERR   制作失败，未更新版本。 " + str(e))
        return False
    finally:
        if stage and exists(stage):
            shutil.rmtree(stage, ignore_errors=True)

    log("")
    log("%s制作完成，新增 %d，更新 %d，删除 %d" % (label, len(added), len(modified), len(pending)))
    log(version_desc(versions))
    log("输出目录: " + OUT)
    return True


def preview_hot(source, extra, include, mode, log):
    state = project_state(source)
    if not state:
        log("ERR   当前工程还没有底包记录，请先制作底包。")
        return
    tag, ref, ref_version = _hot_reference(state, mode)
    rules = build_ignore(source, extra, include)
    cur = scan_source(source, rules, log=log)
    added, modified, deleted = diff(cur, ref, rules)
    log(version_desc(state))
    log("与 %s 相比（%s）新增 %d，修改 %d，删除 %d" % (
        ref_version, tag, len(added), len(modified), len(deleted)))


    for tag, paths in (("  + ", added), ("  ~ ", modified), ("  - ", deleted)):
        for r in paths[:80]:
            log(tag + r)
        if len(paths) > 80:
            log("  … 另有 %d 项" % (len(paths) - 80))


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
    if a.versions:
        print(version_desc(project_state(source)))
    elif a.ignored:
        rows = list_ignored(source, extra, include)
        print(ignore_summary(rows))
        for row in rows:
            print("\t".join(row))
    elif a.base or a.hot:
        make = make_base if a.base else make_hot_last if a.hot_last else make_hot
        if make(source, extra, include, print):
            save_config({"source": source, "target": target, "extra": extra, "include": include})
    elif a.clean:
        clean_output(print)
    elif a.preview:
        preview_hot(source, extra, include,
                   "incremental" if a.hot_last else "full", print)
    elif a.apply:
        save_config(dict(cfg, target=target))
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


def ignore_summary(rows):
    dirs = sum(row[1] == "文件夹" for row in rows)
    return "%d 个文件夹    %d 个文件" % (dirs, len(rows) - dirs)


def _ignore_view(parent, get_inputs, refresh_versions, keep_paths, inputs):
    """仅枚举名称。修改规则时取消过时的扫描，结果只在主线程显示。"""
    import tkinter as tk
    from tkinter import ttk, font

    tools = ttk.Frame(parent)
    tools.pack(fill="x", padx=8, pady=6)
    query = tk.StringVar()
    kind = tk.StringVar(value="全部")
    summary = tk.StringVar()
    ttk.Label(tools, textvariable=summary).pack(side="left")
    refresh_btn = ttk.Button(tools, text="刷新", width=7, command=lambda: schedule(0))
    refresh_btn.pack(side="right")
    copy_btn = ttk.Button(tools, text="复制清单", width=10, command=lambda: copy_rows(visible))
    copy_btn.pack(side="right", padx=5)
    ttk.Entry(tools, textvariable=query, width=19).pack(side="right")
    ttk.Label(tools, text="搜索").pack(side="right", padx=(6, 4))
    ttk.Combobox(tools, width=7, textvariable=kind, state="readonly",
                 values=("全部", "文件夹", "文件")).pack(side="right")

    frame = ttk.Frame(parent)
    note = tk.StringVar()
    hint = "可多选，右键可保留任意上级文件夹。"
    actions = ttk.Frame(parent)
    actions.pack(side="bottom", fill="x", padx=8, pady=6)
    keep = ttk.Button(actions, text="保留所选", command=lambda: keep_paths(selected()))
    keep.pack(side="left")
    keep_parent = ttk.Button(actions, text="保留上级文件夹", command=lambda: keep_paths([parent_path()]))
    keep_parent.pack(side="left", padx=6)
    ttk.Label(actions, textvariable=note, foreground="#555").pack(side="left", padx=5)
    frame.pack(fill="both", expand=True, padx=8)
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(0, weight=1)
    height = font.nametofont("TkDefaultFont").metrics("linespace") + 9
    ttk.Style().configure("Ignored.Treeview", rowheight=height)
    tree = ttk.Treeview(frame, columns=("path", "kind", "origin", "rule"),
                        show="headings", height=5, style="Ignored.Treeview")
    for key, title, width in (("path", "相对路径", 410), ("kind", "类型", 75),
                              ("origin", "来源", 115), ("rule", "命中规则", 200)):
        tree.column(key, width=width, minwidth=width if key != "path" else 260,
                    stretch=key == "path", anchor="w")
        tree.heading(key, text=title, anchor="w")
    tree.tag_configure("folder", foreground="#17548c")
    tree.tag_configure("stripe", background="#f4f7fa")
    sy = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    sx = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
    tree.grid(row=0, column=0, sticky="nsew")
    sy.grid(row=0, column=1, sticky="ns")
    sx.grid(row=1, column=0, sticky="ew")

    rows = []
    visible = []
    loading = False
    scan_id = None
    insert_id = None
    cancelled = None

    def copy_rows(items):
        if items:
            parent.clipboard_clear()
            parent.clipboard_append("\n".join("\t".join(row) for row in items))
            note.set("已复制 %d 项" % len(items))

    def copy_selection(event):
        copy_rows([(tree.set(i, "path"),) for i in tree.selection()])
        return "break"

    tree.bind("<Control-c>", copy_selection)

    def selected():
        return [tree.set(i, "path") for i in tree.selection()]

    def parent_path():
        paths = selected()
        if not paths:
            return ""
        for folder in parent_folders(paths[0]):
            if all(p.startswith(folder + "/") for p in paths):
                return folder
        return ""

    def selection_changed(*_):
        folder = parent_path()
        editable = inputs[0].instate(["!disabled"])
        keep.configure(state="normal" if editable and tree.selection() else "disabled")
        keep_parent.configure(state="normal" if editable and folder else "disabled",
                              text="保留 " + folder + "/" if folder and len(folder) <= 24 else "保留上级文件夹")

    def context_menu(event):
        item = tree.identify_row(event.y)
        if not item or inputs[0].instate(["disabled"]):
            return
        if item not in tree.selection():
            tree.selection_set(item)
        menu = tk.Menu(tree, tearoff=False)
        menu.add_command(label="保留所选", command=lambda: keep_paths(selected()))
        for folder in parent_folders(tree.set(item, "path")):
            menu.add_command(label="保留 " + folder + "/", command=lambda p=folder: keep_paths([p]))
        menu.add_separator()
        menu.add_command(label="复制路径", command=lambda: copy_selection(None))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
            menu.destroy()

    tree.bind("<<TreeviewSelect>>", selection_changed)
    tree.bind("<Button-3>", context_menu)

    def render(*_):
        nonlocal visible, insert_id
        if insert_id is not None:
            parent.after_cancel(insert_id)
            insert_id = None
        tree.delete(*tree.get_children())
        selection_changed()
        needle, choice = query.get().strip().casefold(), kind.get()
        visible = [r for r in rows if (choice == "全部" or r[1] == choice)
                   and needle in "\t".join(r).casefold()]
        copy_btn.configure(state="normal" if visible else "disabled")
        if loading:
            return
        summary.set(ignore_summary(visible))
        note.set(hint if visible else ("没有匹配项" if rows else "当前工程没有命中的忽略项"))

        def batch(offset):
            nonlocal insert_id
            for i, row in enumerate(visible[offset:offset + 250], offset):
                tags = ["folder"] if row[1] == "文件夹" else []
                if i % 2:
                    tags.append("stripe")
                tree.insert("", "end", values=row, tags=tags)
            insert_id = parent.after(1, batch, offset + 250) if offset + 250 < len(visible) else None

        batch(0)

    def scan():
        nonlocal scan_id
        scan_id = None
        args = get_inputs()
        token = cancelled
        result = queue.Queue()

        def worker():
            try:
                result.put(list_ignored(*args, cancelled=token.is_set))
            except Exception as exc:
                result.put(exc)

        def poll():
            nonlocal loading, rows
            if token.is_set():
                return
            try:
                value = result.get_nowait()
            except queue.Empty:
                parent.after(60, poll)
                return
            if isinstance(value, Exception):
                summary.set("无法读取清单")
                note.set(str(value))
                return
            rows = value
            loading = False
            render()

        threading.Thread(target=worker, daemon=True).start()
        poll()

    def schedule(delay=300):
        nonlocal cancelled, loading, rows, scan_id
        if cancelled:
            cancelled.set()
        cancelled = threading.Event()
        if scan_id is not None:
            parent.after_cancel(scan_id)
        rows = []
        loading = True
        render()
        summary.set("正在扫描忽略项…")
        note.set(hint)
        refresh_versions()
        scan_id = parent.after(delay, scan)

    query.trace_add("write", render)
    kind.trace_add("write", render)
    return schedule, selection_changed


def run_gui():
    import tkinter as tk
    root = tk.Tk()
    build_gui(root)
    root.mainloop()


def build_gui(root):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, scrolledtext, font

    cfg = load_config()
    root.title("Unity 增量同步工具 (mygit)")
    root.geometry("900x680")
    root.minsize(765, 575)

    status_v = tk.StringVar(value="就绪")
    ttk.Label(root, textvariable=status_v, anchor="w").pack(side="bottom", fill="x", padx=12, pady=(0, 4))
    bar = ttk.Progressbar(root, mode="indeterminate")
    bar.pack(side="bottom", fill="x", padx=8, pady=(0, 2))

    nb = ttk.Notebook(root)
    nb.pack(fill="both", expand=True, padx=8, pady=8)
    f1 = ttk.Frame(nb, padding=(8, 6))
    nb.add(f1, text="① 制作包 (开发机)")
    f1.columnconfigure(1, weight=1)
    f1.rowconfigure(5, weight=1)
    src_v = tk.StringVar(value=cfg["source"])
    ign_v = tk.StringVar(value=cfg["extra"])
    inc_v = tk.StringVar(value=cfg["include"])
    tgt_v = tk.StringVar(value=cfg["target"])

    def browse(var):
        path = filedialog.askdirectory(initialdir=var.get())
        if path:
            var.set(path)

    inputs = []
    for i, (title, var) in enumerate((("Unity 工程目录", src_v),
                                      ("额外忽略（逗号分隔）", ign_v),
                                      ("强制包含（逗号分隔）", inc_v))):
        ttk.Label(f1, text=title).grid(row=i, column=0, sticky="w", padx=(0, 12), pady=4)
        field = ttk.Entry(f1, textvariable=var, width=50)
        field.grid(row=i, column=1, sticky="ew")
        inputs.append(field)
    browse_src = ttk.Button(f1, text="浏览", command=lambda: browse(src_v))
    browse_src.grid(row=0, column=2, padx=(6, 0))
    inputs.append(browse_src)

    def get_inputs():
        return src_v.get().strip(), ign_v.get(), inc_v.get()

    strip = tk.Frame(f1, background="#eaf2fc", padx=12, pady=8)
    strip.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(8, 4))
    number_font = font.nametofont("TkDefaultFont").copy()
    number_font.configure(size=13, weight="bold")
    strip.number_font = number_font
    fields = {}
    for pos, (key, title) in enumerate((("base_version", "底包版本"),
                                        ("latest_version", "最新版本"))):
        strip.columnconfigure(pos * 2 + 1, weight=1)
        tk.Label(strip, text=title, bg="#eaf2fc", fg="#34495f").grid(row=0, column=pos * 2)
        fields[key] = tk.StringVar()
        tk.Label(strip, textvariable=fields[key], font=number_font, bg="#eaf2fc",
                 fg="#1154a0").grid(row=0, column=pos * 2 + 1, sticky="w", padx=(6, 10))
    version_note = tk.StringVar()
    tk.Label(strip, textvariable=version_note, fg="#445b79", bg="#eaf2fc").grid(row=0, column=4)

    def refresh_versions():
        try:
            state = project_state(get_inputs()[0])
            note = "尚未制作底包" if not state else ""
            if state and state.get("legacy_base"):
                note = "旧快照起编"
            if state and state["baseline_version"] != state["base_version"]:
                note = "旧基线已推进，全量热更需重做底包"
        except (OSError, ValueError, TypeError, AttributeError):
            state, note = None, "快照读取失败"
        version_note.set(note)
        for key, var in fields.items():
            var.set(state[key] if state else "—")

    box = ttk.Frame(f1)
    box.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(1, 6))
    details = ttk.Notebook(f1)
    details.grid(row=5, column=0, columnspan=3, sticky="nsew")
    ignored = ttk.Frame(details)
    details.add(ignored, text="  忽略清单  ")
    kept = ttk.Frame(details, padding=8)
    details.add(kept, text="  保留规则  ")
    logs = ttk.Frame(details)
    details.add(logs, text="  制作日志  ")
    log1 = scrolledtext.ScrolledText(logs, height=8)
    log1.pack(fill="both", expand=True)

    def L1(s):
        log1.insert("end", s + "\n")
        log1.see("end")

    def save_rules(include=None):
        if inputs[0].instate(["disabled"]):
            return
        value = inc_v.get() if include is None else include
        try:
            save_config(dict(load_config(), extra=ign_v.get(), include=value))
        except OSError as exc:
            messagebox.showerror("无法保存规则", str(exc))
            return
        if include is not None:
            inc_v.set(include)
        status_v.set("已保存忽略与保留规则，工程 .gitignore 保持不变")

    def change_rules(paths, remove=False):
        if paths:
            try:
                save_rules(edit_includes(inc_v.get(), paths, remove))
            except ValueError as exc:
                messagebox.showwarning("无法更改规则", str(exc))

    save_btn = ttk.Button(f1, text="保存规则", command=save_rules)
    save_btn.grid(row=1, rowspan=2, column=2, sticky="nsew", padx=(6, 0), pady=3)
    inputs.append(save_btn)

    def add_folder():
        source = get_inputs()[0]
        folder = filedialog.askdirectory(initialdir=source)
        if not folder:
            return
        try:
            rel = relpath(folder, source).replace(os.sep, "/")
            if rel in (".", "..") or rel.startswith("../"):
                raise ValueError
        except ValueError:
            messagebox.showwarning("无效路径", "请选择当前工程内的子文件夹。")
            return
        change_rules([rel])

    bar_kept = ttk.Frame(kept)
    bar_kept.pack(fill="x", pady=(0, 6))
    ttk.Label(bar_kept, text="下列路径及其内容优先保留。取消后重新按忽略规则判断。").pack(side="left")
    kept_list = tk.Listbox(kept, selectmode="extended", exportselection=False, height=4,
                          font="TkDefaultFont", activestyle="none")
    remove_btn = ttk.Button(bar_kept, text="取消保留", command=lambda: change_rules(
        [kept_list.get(i) for i in kept_list.curselection()], remove=True))
    remove_btn.pack(side="right")
    add_btn = ttk.Button(bar_kept, text="添加文件夹", command=add_folder)
    add_btn.pack(side="right", padx=6)
    inputs.extend([add_btn, remove_btn])
    scroll = ttk.Scrollbar(kept, command=kept_list.yview)
    scroll.pack(side="right", fill="y")
    kept_list.configure(yscrollcommand=scroll.set)
    kept_list.pack(fill="both", expand=True)

    def show_kept(*_):
        items = list(_entries(inc_v.get()))
        kept_list.delete(0, "end")
        if items:
            kept_list.insert("end", *items)
        details.tab(kept, text="  保留规则 (%d)  " % len(items))

    inc_v.trace_add("write", show_kept)
    show_kept()
    refresh, refresh_selection = _ignore_view(ignored, get_inputs, refresh_versions, change_rules, inputs)
    for var in (src_v, ign_v, inc_v):
        var.trace_add("write", lambda *_: refresh())
    refresh(0)

    def start_dev(title, task):
        log1.delete("1.0", "end")
        details.select(logs)
        run_task(title, task, L1)

    def do_make(make, title):
        source, extra, include = get_inputs()
        target = tgt_v.get()
        if make == make_base and not messagebox.askyesno(
                title, "将打包全部有效资源并替换原有基线和输出。\n确定继续吗？"):
            return

        def worker(log):
            if make(source, extra, include, log):
                save_config(dict(source=source, target=target, extra=extra, include=include))

        start_dev("正在" + title, worker)

    def do_prev(mode):
        args = get_inputs()
        title = "正在预览全量热更" if mode == "full" else "正在预览增量热更"
        start_dev(title, lambda log: preview_hot(*args, mode, log))

    def do_undo1():
        if messagebox.askyesno("撤销", "要把版本和基线恢复到上次制作前吗？输出目录保持不变。"):
            start_dev("正在撤销上次制作", undo_make)

    def do_clean():
        if messagebox.askyesno("清理输出目录", "将清空输出目录，保留版本和快照。确定继续吗？"):
            start_dev("正在清理输出目录", clean_output)

    for i in range(15):
        box.columnconfigure(i, weight=1, uniform="actions")
    dev_buttons = []
    for i, (label, make) in enumerate((("制作底包（全部资源）", make_base),
                                       ("全量热更", make_hot),
                                       ("增量热更", make_hot_last))):
        btn = ttk.Button(box, text=label, command=lambda m=make, t=label: do_make(m, t))
        btn.grid(row=0, column=i * 5, columnspan=5, sticky="ew", padx=2, pady=3, ipady=3)
        dev_buttons.append(btn)
    for i, (label, action) in enumerate((("预览全量热更", lambda: do_prev("full")),
                                         ("预览增量热更", lambda: do_prev("incremental")),
                                         ("撤销上次制作", do_undo1),
                                         ("清理输出目录", do_clean), ("打开输出目录", lambda: open_output(L1)))):
        btn = ttk.Button(box, text=label, command=action)
        btn.grid(row=2, column=i * 3, columnspan=3, sticky="ew", padx=2, pady=2)
        dev_buttons.append(btn)
    for i, hint in enumerate(("包含全部有效文件，重置底包版本", "对比底包，包含至今全部改动", "对比上个版本，仅包含本次改动")):
        ttk.Label(box, text=hint, foreground="#555", anchor="center").grid(
            row=1, column=i * 5, columnspan=5, sticky="ew", pady=(0, 4))


    # ============ 页2: 远端机 - 应用包 ============
    f2 = ttk.Frame(nb)
    nb.add(f2, text="② 应用包 (远端机)")
    ttk.Label(f2, text="本机 Unity 工程目录:").grid(row=0, column=0, sticky="w", pady=3)
    target_entry = ttk.Entry(f2, textvariable=tgt_v, width=60)
    target_entry.grid(row=0, column=1, sticky="ew")
    browse_target = ttk.Button(f2, text="浏览", command=lambda: browse(tgt_v))
    browse_target.grid(row=0, column=2, padx=4)
    inputs.extend([target_entry, browse_target])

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
            target = tgt_v.get()
            save_config(dict(load_config(), target=target))
            run_task("正在应用包(覆盖+删除)", lambda lg: apply_remote(target, lg), L2)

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
    all_btns = inputs + dev_buttons + [apply_btn, undo2_btn]

    def set_busy_state(running):
        st = "disabled" if running else "normal"
        for b in all_btns:
            b.config(state=st)
        refresh_selection()

    def run_task(title, task, logfn):
        if busy["flag"]:
            return
        busy["flag"] = True
        set_busy_state(True)
        bar.start(12)
        t0 = time.time()
        q = queue.Queue()
        failed = False

        def worker():
            try:
                task(lambda s: q.put(str(s)))
            except Exception as e:
                q.put("ERR   " + repr(e))
            q.put(None)  # 结束标记

        threading.Thread(target=worker, daemon=True).start()

        def pump():
            nonlocal failed
            done = False
            lines = []
            try:
                for _ in range(500):
                    item = q.get_nowait()
                    if item is None:
                        done = True
                        break
                    if item.startswith("ERR "):
                        failed = True
                    lines.append(item)
            except queue.Empty:
                pass
            if lines:
                logfn("\n".join(lines))
            if done:
                bar.stop()
                set_busy_state(False)
                busy["flag"] = False
                refresh(0)
                status_v.set("%s%s，用时 %.1f 秒" % (title[2:], "失败" if failed else "完成", time.time() - t0))
            else:
                status_v.set("%s... 已用时 %.0f 秒 (执行中, 请勿关闭窗口)" % (title, time.time() - t0))
                root.after(10 if lines else 120, pump)

        pump()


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

    p = argparse.ArgumentParser(description="Unity 增量同步工具 (mygit v6)")
    p.add_argument("--versions", action="store_true", help="查看底包版本和最新版本")
    p.add_argument("--ignored", action="store_true", help="列出实际忽略的目录和文件")
    p.add_argument("--base", action="store_true", help="制作底包版本(全部资源)")
    p.add_argument("--hot", action="store_true", help="制作全量热更（相对于底包）")
    p.add_argument("--clean", action="store_true", help="清理输出目录(不影响基线)")
    p.add_argument("--preview", action="store_true", help="预览改动")
    p.add_argument("--apply", action="store_true", help="远端应用包(覆盖+删除)")
    p.add_argument("--undo", action="store_true", help="撤销上次操作(--mode remote 为远端撤销)")
    p.add_argument("--mode", choices=["dev", "remote"], help="undo 时区分制作侧/远端侧")
    p.add_argument("--hot-last", action="store_true", help="配合 --hot/--preview 使用增量热更（相对于上一版本）")
    p.add_argument("--open", action="store_true", help="打开输出目录(资源管理器)")
    p.add_argument("--source")
    p.add_argument("--target")
    p.add_argument("--extra", help="额外忽略目录、文件或通配符（逗号分隔）")
    p.add_argument("--include", help="强制包含(例外)目录, 即使被 .gitignore 忽略也纳入同步, 逗号分隔, 全路径; 默认 Assets/Art")
    a = p.parse_args()
    if any([a.base, a.hot, a.preview, a.apply, a.undo, a.open, a.clean, a.versions, a.ignored]):
        run_cli(a)
    else:
        try:
            run_gui()
        except Exception as e:
            print("无法启动 GUI (%s)。可用命令行: --base / --hot / --preview / --apply / --undo / --open" % e)


if __name__ == "__main__":
    main()

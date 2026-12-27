#!/usr/bin/env python3
"""下载并汇总上游规则源（Merge.yml 的「Download upstream sources」步骤调用）。

唯一源表是 sources/sources.yaml。原先内嵌在 Merge.yml 里的下载逻辑原样搬到这里，
行为等价：

  * 远程源用 curl 抓取，硬上限不变（--proto/--proto-redir '=https'、--max-redirs 3、
    --max-filesize 5 MiB、--connect-timeout 10 --max-time 30、--retry 3 --retry-delay 2）
  * 所有集合的远程源摊平为唯一 URL，限流并发 MAX_PARALLEL=8；启动时断言源在源表中
    只登记一次（重复会在并发下载时争抢同一 .part / 快照）
  * plausible()：非空、前 400 字节无 HTML 标签、不是 JSON 错误体、非空行 >= 3
  * 截断护栏：旧快照存在且新响应非空行 < 旧快照的 SNAPSHOT_MIN_RATIO%（默认 90）
    → 标「响应疑似截断」、沿用旧快照、不覆盖
  * 200 但不是规则集 / 疑似截断：sleep 1 后带 Cache-Control: no-cache 重试 1 次
  * 抓取失败：有旧快照则沿用并在 manifest 写降级行；没有快照直接失败、不猜内容
  * 内容未变（cmp 相同）保留旧时间戳，避免产生只改时间的空提交
  * 按源表顺序把各源拼回 repo/Ruleset/<集合>.list（每个源后追加一个换行）
  * 重建 .github/upstream-cache/manifest.tsv（按 slug 排序），清掉不再引用的孤儿快照
  * 写 $WORK/<slug>.tsv、$WORK/<集合>.meta、$WORK/degraded.tsv / degraded.md
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - Merge 先跑 ensure_pyyaml.sh
    yaml = None

MAX_PARALLEL = 8

CURL_OPTS = [
    "-fsSL",
    "--retry", "3", "--retry-delay", "2", "--retry-connrefused",
    "--connect-timeout", "10", "--max-time", "30",
    "--max-filesize", "5242880",
    "--proto", "=https", "--proto-redir", "=https", "--max-redirs", "3",
]
CURL_RETRY_OPTS = [
    "-fsSL",
    "-H", "Cache-Control: no-cache",
    "--retry", "1", "--retry-delay", "1", "--retry-connrefused",
    "--connect-timeout", "10", "--max-time", "30",
    "--max-filesize", "5242880",
    "--proto", "=https", "--proto-redir", "=https", "--max-redirs", "3",
]


class SourcesError(ValueError):
    """sources/sources.yaml 不合法或源表约束被违反。"""


def _write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def load_sources(repo_root):
    """读取并校验 sources/sources.yaml。

    返回 (upstreams, sets)：
      upstreams[key] = {"name", "license", "readme"}
      sets[name] = [{"ref", "url", "local", "upstream", "license"}, ...]（保持文件顺序）
    不合法时抛 SourcesError。
    """
    root = Path(repo_root)
    cfg = root / "sources" / "sources.yaml"
    if not cfg.is_file():
        raise SourcesError(f"缺少源表 {cfg}")
    if yaml is None:
        raise SourcesError("需要 PyYAML 解析 sources/sources.yaml")
    try:
        doc = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    except Exception as e:
        raise SourcesError(f"YAML 解析失败: {str(e).splitlines()[0]}")
    if not isinstance(doc, dict):
        raise SourcesError("顶层必须是映射")
    if doc.get("schema") != 1:
        raise SourcesError(f"不支持的 schema: {doc.get('schema')!r}")

    raw_up = doc.get("upstreams")
    if not isinstance(raw_up, dict) or not raw_up:
        raise SourcesError("upstreams 必须是非空映射")
    upstreams = {}
    for key, val in raw_up.items():
        if not isinstance(val, dict):
            raise SourcesError(f"upstreams.{key} 必须是映射")
        name, license_ = val.get("name"), val.get("license")
        if not isinstance(name, str) or not name.strip():
            raise SourcesError(f"upstreams.{key}.name 缺失")
        if not isinstance(license_, str) or not license_.strip():
            raise SourcesError(f"upstreams.{key}.license 缺失")
        readme = val.get("readme", True)
        if not isinstance(readme, bool):
            raise SourcesError(f"upstreams.{key}.readme 必须是布尔值")
        upstreams[str(key)] = {"name": name, "license": license_, "readme": readme}

    raw_sets = doc.get("sets")
    if not isinstance(raw_sets, dict) or not raw_sets:
        raise SourcesError("sets 必须是非空映射")
    sets = {}
    seen_refs = {}
    for sname, entries in raw_sets.items():
        sname = str(sname)
        if not sname or not isinstance(entries, list) or not entries:
            raise SourcesError(f"sets.{sname} 必须是非空列表")
        out = []
        for idx, entry in enumerate(entries):
            where = f"sets.{sname}[{idx}]"
            if not isinstance(entry, dict):
                raise SourcesError(f"{where} 必须是映射")
            has_url, has_local = "url" in entry, "local" in entry
            if has_url == has_local:
                raise SourcesError(f"{where} 必须且只能有 url 或 local 之一")
            up = entry.get("upstream")
            if up not in upstreams:
                raise SourcesError(f"{where} 未定义 upstream: {up!r}")
            if has_url:
                url = entry["url"]
                if not isinstance(url, str) or not url.startswith("https://"):
                    raise SourcesError(f"{where}.url 必须是 https URL: {url!r}")
                local_path, ref = None, url
            else:
                local_path = entry["local"]
                if (not isinstance(local_path, str) or not local_path
                        or local_path.startswith("/") or ".." in Path(local_path).parts):
                    raise SourcesError(f"{where}.local 必须是仓库内相对路径: {local_path!r}")
                url, ref = None, "local:" + local_path
            if ref in seen_refs:
                raise SourcesError(
                    "同一上游 URL 在源表中重复登记（会导致并发写同一 .part/快照，已中止）："
                    f"{ref}（{seen_refs[ref]} 与 {sname}）")
            seen_refs[ref] = sname
            out.append({
                "ref": ref, "url": url, "local": local_path,
                "upstream": str(up), "license": upstreams[up]["license"],
            })
        sets[sname] = out
    return upstreams, sets


def sha8(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def slug_for(url):
    """URL -> 人类可读的快照文件名，例如 china_ip_ipv6-96c451d8.txt 的 slug 部分。"""
    base = re.sub(r"[?#].*$", "", url)
    base = base.rsplit("/", 1)[-1]
    base = re.sub(r"\.[A-Za-z0-9]*$", "", base)
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    if not base:
        base = "source"
    return f"{base}-{sha8(url)}"


def nonempty_lines_bytes(data):
    """非空行数：plausible 与截断护栏共用同一口径（等价 grep -cv '^[[:space:]]*$'）。"""
    return sum(1 for line in data.split(b"\n") if line.strip())


def _is_json_error_body(data):
    """等价 jq -e .：整文件可解析为 JSON 流且最后一个值非 null/false。"""
    text = data.decode("utf-8", errors="replace").strip()
    if not text:
        return False
    dec = json.JSONDecoder()
    idx, last, found = 0, None, False
    try:
        while idx < len(text):
            while idx < len(text) and text[idx].isspace():
                idx += 1
            if idx >= len(text):
                break
            last, idx = dec.raw_decode(text, idx)
            found = True
    except ValueError:
        return False
    return found and last is not None and last is not False


def plausible(data):
    """HTML 挑战页、被截断/错误的响应不能写进快照。"""
    if not data:
        return False
    head = data[:400].lower()
    if any(tag in head for tag in (b"<!doctype", b"<html", b"<head", b"<body")):
        return False
    if _is_json_error_body(data):
        return False
    if nonempty_lines_bytes(data) < 3:
        return False
    return True


def check_response(data, old_data, pct):
    """返回空串=可用，否则输出降级原因（与 manifest 第 4 列一致）。"""
    if not plausible(data):
        return "响应不是规则集"
    if old_data is not None:
        nl = nonempty_lines_bytes(data)
        ol = nonempty_lines_bytes(old_data)
        if ol != 0 and nl * 100 < ol * pct:
            return "响应疑似截断"
    return ""


def last_ok_of(manifest_path, slug):
    """取 manifest 中该源的时间戳（最近一次内容变化时间）；缺行/空值返回空串。"""
    if not manifest_path.is_file():
        return ""
    with open(manifest_path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if cols and cols[0] == slug:
                return cols[2] if len(cols) > 2 else ""
    return ""


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_curl(opts, part, url):
    try:
        r = subprocess.run(["curl"] + opts + ["-o", str(part), url], check=False)
    except FileNotFoundError:
        return False
    return r.returncode == 0


def download_one(entry, work_dir, cache_dir, manifest_path, pct):
    """下载单个远程 URL（在线程池中并发执行）。

    返回 dict：status = ok | degraded | failed，slug/url/reason。
    硬失败（无旧快照）通过返回值回传，由主线程汇总后整轮 exit 1。
    """
    url = entry["url"]
    slug = slug_for(url)
    cache = cache_dir / f"{slug}.txt"
    part = work_dir / f"{slug}.part"
    reason = ""

    if not _run_curl(CURL_OPTS, part, url):
        reason = "下载失败"
    else:
        old = cache.read_bytes() if cache.is_file() else None
        reason = check_response(part.read_bytes(), old, pct)
        if reason:
            # 200 但不是规则集（HTML 挑战页等）/ 疑似截断：短暂停顿后带 no-cache 重试一次
            time.sleep(1)
            if _run_curl(CURL_RETRY_OPTS, part, url):
                old = cache.read_bytes() if cache.is_file() else None
                reason = check_response(part.read_bytes(), old, pct)
            else:
                reason = "下载失败"

    if not reason:
        data = part.read_bytes()
        old = cache.read_bytes() if cache.is_file() else None
        # 内容没变就保留旧时间戳：否则每次运行都会产生一个「只改了 manifest 时间」的
        # 空提交，历史里全是噪音
        if old is not None and data == old:
            ts = last_ok_of(manifest_path, slug)
            # 旧 manifest 缺行/时间戳为空时兜底为当前时间（避免永久写空时间戳）
            if not ts:
                ts = _now()
            part.unlink()
        else:
            os.replace(str(part), str(cache))
            ts = _now()
        status, ts, reason = "ok", ts, "ok"
    elif cache.is_file():
        # 沿用最近一次成功的内容；时间戳保持旧值，一眼能看出快照有多旧
        status, ts = "degraded", last_ok_of(manifest_path, slug)
        if part.exists():
            part.unlink()
    else:
        # 没有可沿用的历史快照：不猜内容，整轮失败
        status, ts = "failed", ""
        if part.exists():
            part.unlink()

    row = f"{slug}\t{url}\t{ts}\t{reason}\n"
    _write_text(work_dir / f"{slug}.tsv", row)
    return {"status": status, "slug": slug, "url": url, "reason": reason}


def run(repo_root, work_dir):
    """执行完整下载/汇总流程；返回进程退出码。"""
    repo_root = Path(repo_root)
    work_dir = Path(work_dir)
    manifest_path = repo_root / ".github" / "upstream-cache" / "manifest.tsv"
    cache_dir = repo_root / ".github" / "upstream-cache"
    ruleset_dir = repo_root / "Ruleset"

    _, sets = load_sources(repo_root)  # 不合法直接抛 SourcesError

    if work_dir.exists():
        shutil.rmtree(str(work_dir))
    (work_dir / "failed").mkdir(parents=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    ruleset_dir.mkdir(parents=True, exist_ok=True)

    # 先做本地源存在性检查（缺失即失败，不静默略过）
    all_entries = [(sname, e) for sname, entries in sets.items() for e in entries]
    for _, e in all_entries:
        if e["local"] is not None:
            src = repo_root / e["local"]
            if not src.is_file() or src.stat().st_size == 0:
                print(f"::error::本地源不存在或为空：{e['ref']}")
                return 1

    # 每集合的 meta（来源与许可，顺序即源表顺序）与空输出文件
    for sname, entries in sets.items():
        _write_text(ruleset_dir / f"{sname}.list", "")
        meta = "".join(f"{e['ref']}\t{e['license']}\n" for e in entries)
        _write_text(work_dir / f"{sname}.meta", meta)

    pct_raw = os.environ.get("SNAPSHOT_MIN_RATIO", "90")
    try:
        pct = int(pct_raw)
    except ValueError:
        pct = 90

    remote = [e for _, e in all_entries if e["url"] is not None]
    results = []
    if remote:
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
            futures = [
                pool.submit(download_one, e, work_dir, cache_dir, manifest_path, pct)
                for e in remote
            ]
            for fut in futures:
                results.append(fut.result())

    failed = [r for r in results if r["status"] == "failed"]
    for r in failed:
        print(f"::error::上游不可用且没有可沿用的历史快照：{r['url']}（{r['reason']}）")
        (work_dir / "failed" / r["slug"]).touch()
    if failed:
        print(f"::error::{len(failed)} 个上游源不可用且没有可沿用的历史快照，构建失败")
        return 1

    # 重建 manifest（按 slug 排序，diff 才稳定；slug 只含 ASCII，等价 LC_ALL=C sort）
    rows = []
    for p in work_dir.glob("*.tsv"):
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.rstrip("\n")
                if line:
                    rows.append(line)
    rows.sort(key=lambda ln: ln.split("\t")[0].encode("utf-8"))
    _write_text(manifest_path, "".join(r + "\n" for r in rows))

    # 清掉已不再被引用的旧快照，避免仓库里留孤儿文件（按字段精确比较，不误伤相邻 slug）
    manifest_slugs = {ln.split("\t")[0] for ln in rows}
    for f in cache_dir.glob("*.txt"):
        if f.name[:-len(".txt")] not in manifest_slugs:
            f.unlink()

    # 按源表顺序把各源内容拼回集合输出（本地源直读，远程源读下载后的快照）
    for sname, e in all_entries:
        if e["local"] is not None:
            data = (repo_root / e["local"]).read_bytes()
        else:
            data = (cache_dir / f"{slug_for(e['url'])}.txt").read_bytes()
        with open(ruleset_dir / f"{sname}.list", "ab") as out:
            out.write(data)
            out.write(b"\n")

    # 空规则集视为致命错误：宁可让任务失败，也不要提交空文件覆盖用户订阅
    for f in sorted(ruleset_dir.glob("*.list")):
        if not f.read_bytes().strip():
            print(f"::error::{f.name} is empty — all upstream sources failed")
            return 1

    # 降级报告：写文件供后续步骤（提交消息 / job summary）使用
    degraded = [ln for ln in rows if (ln.split("\t")[3] if len(ln.split("\t")) > 3 else "") != "ok"]
    _write_text(work_dir / "degraded.tsv", "".join(r + "\n" for r in degraded))
    if degraded:
        lines = ["以下上游源本次抓取失败，已沿用最近一次成功的快照：", ""]
        for row in degraded:
            cols = row.split("\t")
            slug, url = cols[0], cols[1] if len(cols) > 1 else ""
            ts = cols[2] if len(cols) > 2 else ""
            reason = cols[3] if len(cols) > 3 else ""
            lines.append(f"- `{url}` — {reason}，快照时间 {ts or '未知'}")
        text = "\n".join(lines) + "\n"
        _write_text(work_dir / "degraded.md", text)
        print(f"::warning::{len(degraded)} 个上游源不可用，已沿用历史快照")
        sys.stdout.write(text)
    else:
        _write_text(work_dir / "degraded.md", "")
        print(f"全部 {len(rows)} 个上游源抓取成功")
    return 0


def main():
    if yaml is None:
        print("::error::fetch_sources.py 需要 PyYAML：CI 由 apt 安装 python3-yaml，本地请先安装 python3-yaml / pyyaml")
        return 1
    repo_root = Path(__file__).resolve().parent.parent
    work_dir = Path(os.environ.get("RUNNER_TEMP") or "/tmp") / "dl"
    try:
        return run(repo_root, work_dir)
    except SourcesError as e:
        print(f"::error::{e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

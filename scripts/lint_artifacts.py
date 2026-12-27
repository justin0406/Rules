#!/usr/bin/env python3
"""推送前的产物 Lint 闸门（Merge.yml 的「Lint artifacts」步骤调用）。

接口与原先内嵌在 Merge.yml 的 Python heredoc 保持一致：
  * 工作目录 = 待校验的仓库根（脚本读取 ./Surge、./Loon、./QuantumultX、./mihomo、
    ./Egern、./singbox、./providers、./sources、./README.md，并用 `git show HEAD:<path>`
    读取上一版产物做回归比对）
  * 环境变量 RULES_TMP = 本次构建的 $WORK 目录（读 sing-box 工具、写 deltas.tsv；
    未设置时回退到 ${RUNNER_TEMP:-/tmp}/dl）

失败时打印全部错误（最多前 80 条）并以 1 退出；通过时打印 `::notice::Lint 通过`。
"""

from __future__ import annotations

import glob
import ipaddress
import json
import os
import re
import subprocess
import sys

try:
    import yaml
except ImportError:  # pragma: no cover - main() 里给出可读报错
    yaml = None

PLATFORMS = ["Surge", "Loon", "QuantumultX", "mihomo", "Egern"]
# 二进制产物（sing-box rule-set）：不能按行解析，只校验魔数、存在性与反编译结果
BINARY_PLATFORMS = ["singbox"]
DOMAIN_TYPES = {"DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "DOMAIN-WILDCARD",
                "HOST", "HOST-SUFFIX", "HOST-KEYWORD", "HOST-WILDCARD"}
IP_TYPES = {"IP-CIDR", "IP-CIDR6", "IP6-CIDR", "IP-ASN", "GEOIP"}
BAD_DOMAIN = re.compile(r"[^A-Za-z0-9._\-]")
BAD_WILDCARD = re.compile(r"[^A-Za-z0-9._\-\*\?]")
EXPECTED_SETS = ["AI", "AppleCN", "AppleProxy", "CDN", "CN", "ChinaIP",
                 "Direct", "GFW", "Speedtest", "TG"]
QX_FORBIDDEN = re.compile(r"^(PROCESS-NAME|DEST-PORT|URL-REGEX|AND|OR|NOT),")
VALID_TYPED = {
    "DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "DOMAIN-WILDCARD", "DOMAIN-REGEX",
    "IP-CIDR", "IP-CIDR6", "IP-ASN", "GEOIP", "PROCESS-NAME",
    "USER-AGENT", "URL-REGEX", "AND", "OR", "NOT", "DEST-PORT",
}

# 一次性迁移豁免：键为 (集合名, 上一版条目数, 本次条目数)，只匹配精确的 prev → cur 跳变。
# 发布后基线更新为 prev == cur，三元组自然不再命中（自动失效，无需手工清理），
# 不会像旧版只判 (集合, cur) 那样永久把集合排除在合计闸门外、每轮刷 warning。
# 2026-12-09 移除 blackmatrix7 后的 AppleProxy 43/38 与 ChinaIP 5802 迁移
# 已被当前基线吸收，故当前无需豁免；将来若再做单次迁移，按三元组登记。
ONE_TIME_EXEMPT = set()


def _read_lines(path):
    with open(path, encoding="utf-8") as fh:
        return fh.readlines()


# --------------------------------------------------------------------------
# 文本平台
# --------------------------------------------------------------------------

def lint_text_list_file(repo_root, rel, platform, base, errs, counts=None):
    """校验单个文本平台 .list 产物；计数写入 counts（供反查 UA/URL-REGEX 条数）。"""
    path = os.path.join(repo_root, rel)
    is_qx = platform == "QuantumultX"
    declared, body = None, 0
    seen_lines = set()
    for i, line in enumerate(_read_lines(path), 1):
        line = line.rstrip("\n")
        if not line:
            continue
        if line.startswith("#"):
            m = re.search(r"规则统计[:：]\s*(\d+)", line)
            if m:
                declared = int(m.group(1))
            continue
        body += 1
        if line in seen_lines:
            errs.append(f"{rel}:{i} 重复条目: {line}")
        seen_lines.add(line)
        parts = line.split(",")
        t = parts[0]
        if counts is not None:
            if t == "USER-AGENT":
                counts["user_agent"] = counts.get("user_agent", 0) + 1
            elif t == "URL-REGEX":
                counts["url_regex"] = counts.get("url_regex", 0) + 1
        if is_qx:
            # QX 每行必须是「类型,值,策略名」，策略名由脚本注入且等于规则集名
            if t == "USER-AGENT":
                ok = len(parts) >= 3 and parts[-1] == base
            else:
                ok = len(parts) == 3 and parts[2] == base
            if not ok:
                errs.append(f"{rel}:{i} QX 字段结构异常({len(parts)}): {line}")
                continue
        elif t in IP_TYPES:
            if len(parts) > 3 or (len(parts) == 3 and parts[2] != "no-resolve"):
                errs.append(f"{rel}:{i} IP 规则含非法选项: {line}")
        elif t in DOMAIN_TYPES or t in ("IP6-CIDR", "USER-AGENT"):
            if t == "USER-AGENT":
                pass  # UA 值本身可能含逗号，不做字段数与字符集约束
            elif t in DOMAIN_TYPES:
                # Surge 允许第三段 extended-matching，其它平台不允许任何第三段
                ok = (len(parts) == 2) or (
                    platform == "Surge" and len(parts) == 3 and parts[2] == "extended-matching")
                if not ok:
                    errs.append(f"{rel}:{i} 域名规则字段数异常({len(parts)}): {line}")
                    continue
                pat = BAD_WILDCARD if t.endswith("WILDCARD") else BAD_DOMAIN
                if pat.search(parts[1]):
                    errs.append(f"{rel}:{i} 非法域名值: {parts[1]}")
            elif len(parts) not in (2, 3):
                errs.append(f"{rel}:{i} IP 规则字段数异常({len(parts)}): {line}")
        if platform != "Surge" and "extended-matching" in line:
            errs.append(f"{rel}:{i} 非 Surge 平台残留专有选项: {line}")
    if declared is not None and declared != body:
        errs.append(f"{rel}: 头部计数 {declared} 与实际 {body} 不一致")


def lint_egern_file(repo_root, rel, errs):
    """校验单个 Egern YAML 产物；返回 user_agent / url_regex 条目数。"""
    path = os.path.join(repo_root, rel)
    declared, body = None, 0
    current_set, seen_by_set = None, {}
    counts = {"user_agent": 0, "url_regex": 0}
    for i, line in enumerate(_read_lines(path), 1):
        line = line.rstrip("\n")
        if line.startswith("#"):
            m = re.search(r"规则统计[:：]\s*(\d+)", line)
            if m:
                declared = int(m.group(1))
            continue
        if re.match(r"^[a-z_]+:\s*$", line):
            current_set = line[:-1].rstrip(":")
            seen_by_set.setdefault(current_set, set())
            continue
        if line.startswith("  - "):
            body += 1
            if current_set == "user_agent_set":
                counts["user_agent"] += 1
            elif current_set == "url_regex_set":
                counts["url_regex"] += 1
            # 不同 set 间同值合法（如 domain_set 与 domain_suffix_set 各有同域名），
            # 只校验同一个 set 内不重复
            if line in seen_by_set.setdefault(current_set, set()):
                errs.append(f"{rel}:{i} 重复条目: {line.strip()}")
            seen_by_set[current_set].add(line)
    if declared is not None and declared != body:
        errs.append(f"{rel}: 头部计数 {declared} 与实际 {body} 不一致")
    return counts


# --------------------------------------------------------------------------
# sing-box .srs
# --------------------------------------------------------------------------

def lint_srs_file(repo_root, rel, singbox_tool, tmp_dir, errs):
    path = os.path.join(repo_root, rel)
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        magic = fh.read(3)
    if magic != b"SRS":
        errs.append(f"{rel}: 不是 sing-box rule-set（魔数 {magic!r}）")
    elif size < 16:
        errs.append(f"{rel}: 体积异常（{size} B）")
    if not os.access(singbox_tool, os.X_OK):
        errs.append(f"{rel}: sing-box 工具不可用（{singbox_tool}），无法校验 .srs 内容与重复")
        return
    tmp_json = os.path.join(tmp_dir or "/tmp", "lint-srs.json")
    r = subprocess.run([singbox_tool, "rule-set", "decompile", rel, "-o", tmp_json],
                       capture_output=True, text=True, cwd=repo_root)
    if r.returncode != 0:
        errs.append(f"{rel}: .srs 反编译失败: {r.stderr.strip()[:200]}")
        return
    try:
        with open(tmp_json, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as e:
        errs.append(f"{rel}: .srs 反编译输出不是合法 JSON: {e}")
        return
    finally:
        if os.path.exists(tmp_json):
            os.remove(tmp_json)
    for rule in data.get("rules", []):
        for field, values in rule.items():
            if isinstance(values, list):
                seen_vals = set()
                for v in values:
                    key = json.dumps(v, sort_keys=True)
                    if key in seen_vals:
                        errs.append(f"{rel}: 规则字段 {field} 存在重复值: {v}")
                    seen_vals.add(key)


# --------------------------------------------------------------------------
# mihomo rule-providers 模板
# --------------------------------------------------------------------------

def check_providers(repo_root, errs, provider_file="providers/rule-providers.yaml"):
    """behavior 必须与目标文本格式兼容（mihomo/*.list 是经典规则文本）。"""
    provider_path = os.path.join(repo_root, provider_file)
    providers = {}
    if not os.path.exists(provider_path):
        errs.append(f"{provider_file} 缺失")
    else:
        try:
            doc = yaml.safe_load("".join(_read_lines(provider_path)))
            providers = doc.get("rule-providers", {}) if isinstance(doc, dict) else {}
            if not isinstance(providers, dict) or not providers:
                errs.append(f"{provider_file}: 缺少 rule-providers 映射")
                providers = {}
        except Exception as e:
            errs.append(f"{provider_file}: YAML 解析失败: {str(e).splitlines()[0]}")
    for name in EXPECTED_SETS:
        entry = providers.get(name)
        if not isinstance(entry, dict):
            errs.append(f"{provider_file}: 缺少集合 {name}")
            continue
        if entry.get("type") != "http":
            errs.append(f"{provider_file}: {name}.type 应为 http")
        if entry.get("format") != "text":
            errs.append(f"{provider_file}: {name}.format 应为 text")
        expected_url = f"https://raw.githubusercontent.com/justin0406/Rules/main/mihomo/{name}.list"
        if entry.get("url") != expected_url:
            errs.append(f"{provider_file}: {name}.url 异常: {entry.get('url')!r}")
        if entry.get("path") != f"./ruleset/{name}.list":
            errs.append(f"{provider_file}: {name}.path 异常: {entry.get('path')!r}")
        if entry.get("interval") != 43200:
            errs.append(f"{provider_file}: {name}.interval 应为 43200")
        behavior = entry.get("behavior")
        if behavior not in ("classical", "domain", "ipcidr"):
            errs.append(f"{provider_file}: {name}.behavior 非法: {behavior!r}")
        target = f"mihomo/{name}.list"
        target_path = os.path.join(repo_root, target)
        if not os.path.exists(target_path):
            errs.append(f"{provider_file}: {name} 指向的 {target} 不存在")
            continue
        lines = [ln.strip() for ln in _read_lines(target_path)
                 if ln.strip() and not ln.startswith("#")]
        for ln in lines:
            if behavior == "classical":
                t = ln.split(",", 1)[0]
                if "," not in ln or t not in VALID_TYPED:
                    errs.append(f"{provider_file}: {name} behavior=classical 但 {target} 行非经典规则: {ln[:80]}")
                    break
            elif behavior == "domain":
                if "," in ln or not re.fullmatch(r"[A-Za-z0-9._*?+\-]+", ln):
                    errs.append(f"{provider_file}: {name} behavior=domain 但 {target} 行不是裸域名: {ln[:80]}")
                    break
            elif behavior == "ipcidr":
                try:
                    ipaddress.ip_network(ln, strict=False)
                except ValueError:
                    errs.append(f"{provider_file}: {name} behavior=ipcidr 但 {target} 行不是 CIDR: {ln[:80]}")
                    break
    for extra in sorted(set(providers) - set(EXPECTED_SETS)):
        errs.append(f"{provider_file}: 未预期的集合 {extra}")


# --------------------------------------------------------------------------
# README 许可表 vs sources/sources.yaml
# --------------------------------------------------------------------------

def check_readme_upstreams(repo_root, errs):
    """README「许可与上游署名」表必须与 sources/sources.yaml 单一源表一致。"""
    from fetch_sources import SourcesError, load_sources
    try:
        upstreams, sets = load_sources(repo_root)
    except SourcesError as e:
        errs.append(f"sources/sources.yaml: {e}")
        return
    readme_path = os.path.join(repo_root, "README.md")
    if not os.path.exists(readme_path):
        errs.append("README.md 缺失，无法校验许可表")
        return

    # 由源表推导：每个上游（跳过 readme:false 的本地源）→ 许可 + 使用它的集合
    expected = {}
    for key, info in upstreams.items():
        if not info.get("readme", True):
            continue
        used = [s for s, entries in sets.items()
                if any(e["upstream"] == key for e in entries)]
        expected[info["name"]] = {"license": info["license"], "sets": set(used)}

    rows = []
    in_section = False
    for line in _read_lines(readme_path):
        s = line.rstrip("\n")
        if s.startswith("## "):
            in_section = s.strip() == "## 许可与上游署名"
            continue
        if not in_section or not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        if cells[0] == "上游" or re.fullmatch(r":?-+:?", cells[0]):
            continue
        m = re.match(r"^\[([^\]]+)\]", cells[0])
        up_name = m.group(1).strip() if m else cells[0]
        rows.append((up_name, cells[1].replace("`", "").strip(), cells[2]))

    seen = set()
    for up_name, license_cell, used_cell in rows:
        if up_name in seen:
            errs.append(f"README.md: 许可表重复列出上游 {up_name}")
            continue
        seen.add(up_name)
        if up_name not in expected:
            errs.append(f"README.md: 许可表列出未在 sources/sources.yaml 登记的上游 {up_name}")
            continue
        exp = expected[up_name]
        exp_license = exp["license"].replace("`", "").strip()
        if license_cell != exp_license:
            errs.append(f"README.md: {up_name} 许可写作 {license_cell!r}，sources.yaml 为 {exp_license!r}")
        used = {x.strip().strip("`") for x in used_cell.split("/") if x.strip()}
        if used != exp["sets"]:
            errs.append(f"README.md: {up_name} 的「用于」列为 {sorted(used)}，"
                        f"由 sources.yaml 推导应为 {sorted(exp['sets'])}")
    for up_name in expected:
        if up_name not in seen:
            errs.append(f"README.md: 许可表缺少上游 {up_name}（sources/sources.yaml 已登记）")


# --------------------------------------------------------------------------
# 回归闸门
# --------------------------------------------------------------------------

def _git_show(path, git_show=None):
    if git_show is not None:
        return git_show(path)
    try:
        return subprocess.check_output(
            ["git", "show", f"HEAD:{path}"],
            stderr=subprocess.DEVNULL, text=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def entry_count(path):
    if path.endswith(".yaml"):
        return sum(1 for line in _read_lines(path)
                   if line.startswith("  - "))
    n = 0
    for line in _read_lines(path):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        n += 1
    return n


def prev_count(path, git_show=None):
    raw = _git_show(path, git_show)
    if raw is None:
        return None
    if path.endswith(".yaml"):
        return sum(1 for line in raw.splitlines() if line.startswith("  - "))
    n = 0
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        n += 1
    return n


def prev_duplicates(path, git_show=None):
    """上一版产物里的重复条目数。

    构建修复（如剥离 extended-matching 后补上去重）会让条目数合法下降，
    降幅恰好等于原先的重复数。回归闸门必须能区分「上游掉了规则」和
    「产物不再重复」，否则第一次修复就会被自己拦住。
    """
    raw = _git_show(path, git_show)
    if raw is None:
        return 0
    seen, dup = set(), 0
    for line in raw.splitlines():
        if path.endswith(".yaml"):
            if not line.startswith("  - "):
                continue
        else:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
        if line in seen:
            dup += 1
        else:
            seen.add(line)
    return dup


def run_regression(repo_root, work_dir, errs, out=sys.stdout, git_show=None,
                   exempt=None):
    """与 HEAD 比较条目数写 deltas.tsv，单文件 >10% / 平台合计 >5% 失败。"""
    if exempt is None:
        exempt = ONE_TIME_EXEMPT
    os.makedirs(work_dir, exist_ok=True)
    with open(os.path.join(work_dir, "deltas.tsv"), "w", encoding="utf-8") as deltas:
        for p in PLATFORMS:
            cur_total = prev_total = 0
            exempt_paths = []
            for path in sorted(glob.glob(os.path.join(repo_root, f"{p}/*"))):
                base = os.path.basename(path)
                rel = f"{p}/{base}"
                cur = entry_count(path)
                prev = prev_count(rel, git_show)
                deltas.write(f"{p}\t{base}\t{'' if prev is None else prev}\t{cur}\n")
                if prev is None:
                    continue
                if prev != cur and (os.path.splitext(base)[0], prev, cur) in exempt:
                    print(f"::warning:: 一次性豁免：{rel} 条目数 {prev} → {cur}，本次不计入跌幅闸门",
                          file=out)
                    exempt_paths.append(rel)
                    continue
                cur_total += cur
                prev_total += prev
                if prev == 0:
                    continue
                # 上一版里的重复条目不算「真规则」：修复去重造成的降幅应当豁免
                dup = prev_duplicates(rel, git_show)
                expected = prev - dup
                if cur >= expected:
                    continue
                drop = (expected - cur) / expected
                if drop > 0.10:
                    errs.append(
                        f"{rel}: 条目数 {expected} → {cur}（-{drop * 100:.1f}%），跌幅超过 10%，疑似上游异常"
                        + (f"（已扣除上一版 {dup} 条重复）" if dup else ""))
                elif drop > 0.05:
                    print(f"::warning:: {rel}: 条目数 {expected} → {cur}（-{drop * 100:.1f}%）",
                          file=out)
            # 合计口径同理：把上一版的重复数从基准里扣掉（豁免文件已整体排除）
            prev_total -= sum(
                prev_duplicates(f"{p}/{os.path.basename(f)}", git_show)
                for f in glob.glob(os.path.join(repo_root, f"{p}/*"))
                if f"{p}/{os.path.basename(f)}" not in exempt_paths)
            if prev_total and cur_total < prev_total * 0.95:
                drop = (prev_total - cur_total) / prev_total
                errs.append(f"{p}/: 合计 {prev_total} → {cur_total}（-{drop * 100:.1f}%），跌幅超过 5%")


def warn_wide_suffixes(repo_root, out=sys.stdout):
    """过宽后缀告警：单标签 DOMAIN-SUFFIX 会吞掉整个 TLD（只告警不改产物）。"""
    for path in sorted(glob.glob(os.path.join(repo_root, "Surge/*.list"))):
        rel = f"Surge/{os.path.basename(path)}"
        wide = []
        for line in _read_lines(path):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split(",")
            if parts[0] == "DOMAIN-SUFFIX" and len(parts) >= 2:
                v = parts[1].strip()
                if v and "." not in v:
                    wide.append(v)
        if wide:
            print(f"::warning:: {rel}: {len(wide)} 条单标签后缀"
                  f"（{', '.join(wide[:10])}{' …' if len(wide) > 10 else ''}），"
                  f"引用该集合会吞掉整个 TLD", file=out)


# --------------------------------------------------------------------------
# 总入口
# --------------------------------------------------------------------------

def lint_repo(repo_root, work_dir, out=sys.stdout, git_show=None, exempt=None):
    """对 repo_root 下的产物做全部检查，返回错误列表（不退出进程）。"""
    if yaml is None:
        raise RuntimeError("Lint 需要 PyYAML：CI 由 apt 安装 python3-yaml，本地请先安装 python3-yaml / pyyaml")
    errs = []

    def g(pattern):
        return sorted(glob.glob(os.path.join(repo_root, pattern)))

    for p in PLATFORMS + BINARY_PLATFORMS:
        if not g(f"{p}/*"):
            errs.append(f"{p}/ 为空或不存在")

    if os.path.isdir(os.path.join(repo_root, "Shadowrocket")):
        errs.append("Shadowrocket/ 不应再存在（已停止产出）")

    for path in g("Egern/*.yaml"):
        rel = f"Egern/{os.path.basename(path)}"
        try:
            yaml.safe_load("".join(_read_lines(path)))
        except Exception as e:
            errs.append(f"{rel}: YAML 解析失败: {str(e).splitlines()[0]}")

    counts = {}
    for p in PLATFORMS:
        if p == "Egern":
            continue
        for path in g(f"{p}/*.list"):
            base = os.path.basename(path)[:-len(".list")]
            rel = f"{p}/{os.path.basename(path)}"
            c = {}
            lint_text_list_file(repo_root, rel, p, base, errs, counts=c)
            counts[(p, base)] = c

    for path in g("Egern/*.yaml"):
        base = os.path.basename(path)[:-len(".yaml")]
        rel = f"Egern/{os.path.basename(path)}"
        counts[("Egern", base)] = lint_egern_file(repo_root, rel, errs)

    # 反查：QA 修复（逗号 UA/URL-REGEX 不再截断）后各平台条数必须与 Surge 一致
    for name in EXPECTED_SETS:
        surge = counts.get(("Surge", name), {})
        qx = counts.get(("QuantumultX", name), {})
        eg = counts.get(("Egern", name), {})
        if ("Surge", name) in counts and ("QuantumultX", name) in counts:
            if qx.get("user_agent", 0) != surge.get("user_agent", 0):
                errs.append(f"QuantumultX/{name}.list: USER-AGENT 条数 {qx.get('user_agent', 0)}"
                            f" 与 Surge 的 {surge.get('user_agent', 0)} 不一致")
        if ("Surge", name) in counts and ("Egern", name) in counts:
            if eg.get("user_agent", 0) != surge.get("user_agent", 0):
                errs.append(f"Egern/{name}.yaml: USER-AGENT 条数 {eg.get('user_agent', 0)}"
                            f" 与 Surge 的 {surge.get('user_agent', 0)} 不一致")
            if eg.get("url_regex", 0) != surge.get("url_regex", 0):
                errs.append(f"Egern/{name}.yaml: URL-REGEX 条数 {eg.get('url_regex', 0)}"
                            f" 与 Surge 的 {surge.get('url_regex', 0)} 不一致")

    # sing-box rule-set 魔数 + 反编译校验字段桶内无重复值
    singbox_tool = os.path.join(work_dir, "sing-box")
    for path in g("singbox/*.srs"):
        rel = f"singbox/{os.path.basename(path)}"
        lint_srs_file(repo_root, rel, singbox_tool, str(work_dir), errs)

    check_providers(repo_root, errs)

    for p in PLATFORMS:
        for path in g(f"{p}/*"):
            rel = f"{p}/{os.path.basename(path)}"
            for i, line in enumerate(_read_lines(path), 1):
                if " //" in line:
                    errs.append(f"{rel}:{i} 残留行内注释: {line.strip()}")

    # ---- 许可署名闸门：每个产物都必须带「# 许可:」与「# 来源:」------------
    for p in PLATFORMS:
        for path in g(f"{p}/*"):
            rel = f"{p}/{os.path.basename(path)}"
            head = []
            for line in _read_lines(path):
                if not line.startswith("#"):
                    break
                head.append(line)
            blob = "".join(head)
            if "# 许可:" not in blob:
                errs.append(f"{rel}: 头部缺少「# 许可:」字段")
            if "# 来源:" not in blob:
                errs.append(f"{rel}: 头部缺少「# 来源:」字段")

    # ---- 平台能力差异闸门：声明删除的类型绝不能出现在产物里 --------------
    for path in g("QuantumultX/*"):
        rel = f"QuantumultX/{os.path.basename(path)}"
        for i, line in enumerate(_read_lines(path), 1):
            if QX_FORBIDDEN.search(line):
                errs.append(f"{rel}:{i} QuantumultX 不支持的类型出现在产物: {line.strip()}")

    run_regression(repo_root, work_dir, errs, out=out, git_show=git_show, exempt=exempt)
    warn_wide_suffixes(repo_root, out=out)

    # 每个集合都必须在每个平台产出 —— 少生成一个平台很难被逐行校验发现
    for p in PLATFORMS + BINARY_PLATFORMS:
        ext = "yaml" if p == "Egern" else ("srs" if p == "singbox" else "list")
        for name in EXPECTED_SETS:
            if not os.path.exists(os.path.join(repo_root, f"{p}", f"{name}.{ext}")):
                errs.append(f"{p}/{name}.{ext} 缺失")

    check_readme_upstreams(repo_root, errs)
    return errs


def main():
    if yaml is None:
        sys.exit("::error::Lint 需要 PyYAML：CI 由 apt 安装 python3-yaml，本地请先安装 python3-yaml / pyyaml")
    work_dir = os.environ.get("RULES_TMP") or os.path.join(
        os.environ.get("RUNNER_TEMP") or "/tmp", "dl")
    repo_root = os.getcwd()
    errs = lint_repo(repo_root, work_dir)
    if errs:
        print("\n".join(errs[:80]))
        print(f"\n::error::Lint 失败，共 {len(errs)} 项")
        return 1
    print("::notice::Lint 通过")
    for p in PLATFORMS:
        n = len(glob.glob(os.path.join(repo_root, p, "*")))
        print(f"  {p}: {n} 个文件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""从归一化规则集生成全部平台产物（Merge.yml 的「Build platforms」步骤调用）。

原先散落在 Merge.yml Step 3–8 的 awk/Python 全部收敛到这里，行为逐字节等价；
共享的 glob2regex / 保序去重 / 头部生成来自 scripts/rulecommon.py（gen_singbox.py 复用）。
流程：
  1. normalize_rules    Step 3 的去注释/剥选项/补类型/去重/权重排序（写 dropped.tsv
                        并把「被丢弃的规则选项」追加进 GITHUB_STEP_SUMMARY）
  2. init_platform_dirs 重建六个平台目录 + providers；删除 Shadowrocket/Stash 历史目录
  3. build_text_platforms  Surge / Loon / QuantumultX / mihomo / Egern
  4. build_providers    mihomo rule-providers 模板
  5. build_singbox      gen_singbox.convert → sing-box rule-set compile → SOURCES.md
"""

from __future__ import annotations

import collections
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gen_singbox  # noqa: E402
from rulecommon import (  # noqa: E402
    _byte_key, ascii_lower, dedupe_preserve_order, glob2regex, is_blank,
    join_lines, parse_meta, read_text, render_header, split_lines, write_text,
)

PLATFORMS = ["Surge", "Loon", "QuantumultX", "mihomo", "Egern", "singbox"]

# =============================================================================
# Step 3: 源文件格式标准化 + 去重排序
#
# 清除非跨平台选项（extended-matching / force-remote-dns 等）：Surge 的
# extended-matching 是「同时用 TLS SNI 与 HTTP Host 头参与匹配」的开关，
# 除 Surge 外没有任何目标平台支持；不清除会让 QuantumultX 把它当策略字段。
# =============================================================================

KNOWN_PREFIX = re.compile(
    r"^(DOMAIN|DOMAIN-SUFFIX|DOMAIN-KEYWORD|DOMAIN-WILDCARD|IP-CIDR|IP-CIDR6|"
    r"IP-ASN|GEOIP|AND|OR|NOT|URL-REGEX|USER-AGENT|PROCESS-NAME|DEST-PORT),")
IPV4_CIDR = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+/[0-9]+$")
IPV6_CANDIDATE = re.compile(r"^[0-9a-fA-F:/]+$")
LOGIC_PREFIX = re.compile(r"^(AND|OR|NOT),")
OPT_NO_RESOLVE_TYPES = re.compile(r"^(IP-CIDR|IP-CIDR6|IP-ASN|GEOIP)$")
OPT_EXTENDED_TYPES = re.compile(r"^DOMAIN(-SUFFIX|-KEYWORD|-WILDCARD)?$")
# 值本身可含逗号的规则类型（F-07）：USER-AGENT / URL-REGEX 没有跨平台选项，
# 逗号之后全部是值的一部分，不能按选项切分，也不能折叠值里的「, 」
OPAQUE_VALUE_PREFIXES = ("USER-AGENT,", "URL-REGEX,")
WEIGHTS = [
    (re.compile(r"^DOMAIN,"), 0),
    (re.compile(r"^DOMAIN-SUFFIX,"), 1),
    (re.compile(r"^DOMAIN-KEYWORD,"), 2),
    (re.compile(r"^DOMAIN-WILDCARD,"), 3),
    (re.compile(r"^IP-CIDR,"), 4),
    (re.compile(r"^IP-CIDR6,"), 5),
    (re.compile(r"^IP-ASN,"), 6),
    (re.compile(r"^PROCESS-NAME,"), 7),
    (re.compile(r"^URL-REGEX,"), 8),
    (re.compile(r"^USER-AGENT,"), 9),
    (re.compile(r"^GEOIP,"), 10),
    (re.compile(r"^AND,"), 11),
    (re.compile(r"^OR,"), 12),
    (re.compile(r"^NOT,"), 13),
    (re.compile(r"^DEST-PORT,"), 14),
]


def sanitize(line, dropped):
    """按旧 awk sanitize() 语义剥掉未知选项/规范化保留选项，并统计被丢弃选项。"""
    f = line.split(",")
    if len(f) < 2:
        return line
    typ, val = f[0], f[1]
    keep = ""
    for opt in f[2:]:
        opt = opt.strip(" \t")
        # no-resolve 只对 IP 类规则有意义，且是唯一跨平台通用的选项
        if opt == "no-resolve" and OPT_NO_RESOLVE_TYPES.match(typ):
            keep = ",no-resolve"
        # extended-matching 仅 Surge 保留，其余平台在各自的转换里剥离
        elif opt == "extended-matching" and OPT_EXTENDED_TYPES.match(typ):
            keep = ",extended-matching"
        elif opt != "" and opt != "no-resolve" and opt != "extended-matching":
            dropped[opt] += 1
    return typ + "," + val + keep


def weight_for(line):
    for rx, weight in WEIGHTS:
        if rx.match(line):
            return weight
    return 15


def normalize_line(raw, dropped):
    """把一行原始规则归一化；返回 None 表示丢弃。"""
    line = re.sub(r" //.*$", "", raw, count=1)
    if is_blank(line):
        return None
    if re.match(r"^[ \t\r\n\v\f]*[#;]", line):
        return None
    if "ad.12306.cn" in line:      # 上游历史遗留的无效条目
        return None
    if "ruleset.skk.moe" in line:  # 过滤自引用域名
        return None
    if line.startswith("."):
        line = "DOMAIN-SUFFIX," + line[1:]
    if not KNOWN_PREFIX.match(line):
        if IPV4_CIDR.match(line):
            line = "IP-CIDR," + line
        elif IPV6_CANDIDATE.match(line) and ":" in line:
            line = "IP-CIDR6," + line
        else:
            line = "DOMAIN," + line
    if line.startswith(OPAQUE_VALUE_PREFIXES):
        # F-07：UA / URL-REGEX 的值可含逗号（如 UA 的「...,Version/17.0」、
        # 正则量词 {1,3}）。旧实现按逗号切选项把逗号之后全部丢掉；这里只收拾
        # 类型分隔符后的空格，值原样保留
        line = re.sub(r", *", ",", line, count=1)
    else:
        # 逻辑规则内含逗号与括号，不能按逗号切分，原样保留
        if not LOGIC_PREFIX.match(line):
            line = sanitize(line, dropped)
        line = re.sub(r", *", ",", line)
    return line


def _sort_key(item):
    weight, line = item
    raw = line.encode("utf-8", "surrogateescape")
    # 等价 LC_ALL=C sort -k1,1n -k2,2：权重、第二字段（到首个空白）、整行兜底
    field2 = re.split(rb"[ \t]+", raw, maxsplit=1)[0]
    return (weight, field2, raw)


def normalize_rules(ruleset_dir, work_dir, summary_path=None):
    """原地归一化 Ruleset/*.list；返回被丢弃选项计数字典。"""
    ruleset_dir, work_dir = Path(ruleset_dir), Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    dropped = collections.Counter()
    for path in sorted(ruleset_dir.glob("*.list")):
        lines, seen = [], set()
        for raw in split_lines(read_text(path)):
            line = normalize_line(raw, dropped)
            if line is None:
                continue
            key = ascii_lower(line)
            if key in seen:
                continue
            seen.add(key)
            lines.append((weight_for(line), line))
        lines.sort(key=_sort_key)
        write_text(path, join_lines([line for _, line in lines]))

    # 被丢弃选项的统计文件（$WORK/dropped.tsv）；降级要可见，而不是静默改语义
    write_text(work_dir / "dropped.tsv",
               "".join(f"{opt}\t{count}\n" for opt, count in sorted(dropped.items())))
    if dropped and summary_path:
        block = [
            "### 被丢弃的规则选项", "",
            "以下选项不在跨平台保留名单内，标准化时被丢弃（降级但可见）：", "",
            "| 选项 | 行数 |", "|---|---:|",
        ]
        block += [f"| `{opt}` | {count} |" for opt, count in sorted(dropped.items())]
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(block) + "\n")
    return dict(dropped)


# =============================================================================
# Step 4: 初始化平台目录
# =============================================================================

def init_platform_dirs(repo_root):
    repo_root = Path(repo_root)
    for p in PLATFORMS:
        shutil.rmtree(str(repo_root / p), ignore_errors=True)
        (repo_root / p).mkdir(parents=True, exist_ok=True)
    # 历史遗留目录：确保不再产出
    for old in ("Shadowrocket", "Stash"):
        shutil.rmtree(str(repo_root / old), ignore_errors=True)
    # 非规则产物单独放：mihomo 的 rule-provider 模板不是规则集
    shutil.rmtree(str(repo_root / "providers"), ignore_errors=True)
    (repo_root / "providers").mkdir(parents=True, exist_ok=True)


# =============================================================================
# Step 5–8: 平台转换
# =============================================================================

def convert_mihomo(lines):
    """mihomo：不支持 USER-AGENT/URL-REGEX；含 ? 的通配符转 DOMAIN-REGEX；去重。

    依据 https://wiki.metacubex.one/config/rules/ ：
      * 不支持 USER-AGENT / URL-REGEX（HTTP 层规则）-> 删除
      * 支持 DOMAIN-WILDCARD（* 与 ?），仍把含 ? 的转 DOMAIN-REGEX：语义等价，
        且对只认 * 的旧版本保持兼容
      * 剥离 extended-matching 后必须重新去重
    """
    out = []
    for raw in lines:
        line = raw.replace(",extended-matching", "")
        if line.startswith(("USER-AGENT,", "URL-REGEX,")):
            continue
        if line.startswith("DOMAIN-WILDCARD,"):
            parts = line.split(",")
            if len(parts) >= 2 and "?" in parts[1]:
                line = "DOMAIN-REGEX," + glob2regex(parts[1])
        out.append(line)
    return dedupe_preserve_order(out)


def convert_loon(lines):
    """Loon：类型全支持，但不认识 extended-matching，剥离后重新去重。"""
    return dedupe_preserve_order(line.replace(",extended-matching", "") for line in lines)


QX_DROP_PREFIXES = ("PROCESS-NAME,", "AND,", "OR,", "NOT,", "DEST-PORT,", "URL-REGEX,")
QX_TYPE_MAP = {
    "DOMAIN": "HOST",
    "DOMAIN-SUFFIX": "HOST-SUFFIX",
    "DOMAIN-KEYWORD": "HOST-KEYWORD",
    "DOMAIN-WILDCARD": "HOST-WILDCARD",
    "IP-CIDR6": "IP6-CIDR",
}


def convert_qx(lines, policy):
    """QuantumultX：类型改写 + 注入策略名 + 去重。

    能力差异（官方 sample.conf [filter_local]）：不支持 PROCESS-NAME / AND / OR /
    NOT / URL-REGEX / DEST-PORT；不支持 no-resolve（否则被当成策略名）；策略名
    由脚本注入为最后一段，因此绝不能残留额外选项字段。
    F-07：USER-AGENT 值本身可含逗号，取类型之后的全部文本，再接策略名。
    """
    out = []
    for raw in lines:
        if raw.startswith(QX_DROP_PREFIXES):
            continue
        parts = raw.split(",")
        typ = QX_TYPE_MAP.get(parts[0], parts[0])
        if typ == "USER-AGENT":
            value = raw.split(",", 1)[1] if "," in raw else ""
        else:
            value = parts[1] if len(parts) > 1 else ""
        out.append(f"{typ},{value},{policy}")
    # 剥掉尾部选项并改写类型后，同一规则可能与已有行完全重复，按输出行去重
    return dedupe_preserve_order(out)


EGERN_ORDER = [
    "domain_set", "domain_suffix_set", "domain_keyword_set", "domain_wildcard_set",
    "ip_cidr_set", "ip_cidr6_set", "asn_set", "geoip_set",
    "url_regex_set", "user_agent_set", "dest_port_set", "domain_regex_set",
]
EGERN_TYPES = {
    "DOMAIN": "domain_set",
    "DOMAIN-SUFFIX": "domain_suffix_set",
    "DOMAIN-KEYWORD": "domain_keyword_set",
    "DOMAIN-WILDCARD": "domain_wildcard_set",
    "IP-CIDR": "ip_cidr_set",
    "IP-CIDR6": "ip_cidr6_set",
    "IP-ASN": "asn_set",
    "GEOIP": "geoip_set",
    "URL-REGEX": "url_regex_set",
    "USER-AGENT": "user_agent_set",
    "DEST-PORT": "dest_port_set",
}
EGERN_SKIP_PREFIXES = ("PROCESS-NAME,", "AND,", "OR,", "NOT,")


def convert_egern(lines):
    """Egern YAML 正文（含可选顶层 no_resolve）。

    能力差异（https://egernapp.com/docs/configuration/rules）：无进程规则（删除
    PROCESS-NAME）；支持 user_agent_set / url_regex_set；AND/OR/NOT 嵌套写法未确认
    暂不产出；值统一单引号（* 是 YAML 别名符、正则反斜杠在双引号里非法转义）；
    含 ? 的通配符转 domain_regex_set（该 key 文档确认存在）。
    F-07：USER-AGENT / URL-REGEX 取类型后的全部文本（值可含逗号）。
    """
    items = {name: [] for name in EGERN_ORDER}
    seen = set()
    for raw in lines:
        line = raw.replace(",extended-matching", "")
        if line.startswith(EGERN_SKIP_PREFIXES):
            continue
        parts = line.split(",")
        typ = parts[0]
        if typ not in EGERN_TYPES:
            continue
        if typ in ("USER-AGENT", "URL-REGEX"):
            val = line.split(",", 1)[1] if "," in line else ""
        else:
            val = parts[1] if len(parts) > 1 else ""
        setname = EGERN_TYPES[typ]
        # 含 ? 的通配符转正则集合（? 在 Egern wildcard 里的支持未确认）
        if typ == "DOMAIN-WILDCARD" and "?" in val:
            setname = "domain_regex_set"
            val = glob2regex(val)
        key = (setname, val)
        if key in seen:
            continue
        seen.add(key)
        items[setname].append(val.replace("'", "''"))

    out_lines = []
    for name in EGERN_ORDER:
        vals = items[name]
        if not vals:
            continue
        out_lines.append(f"{name}:")
        for v in vals:
            out_lines.append(f"  - '{v}'")
    body = join_lines(out_lines)
    # no_resolve 是 Egern 规则集文件的合法顶层 key，仅对 IP 类规则生效
    if any(",no-resolve" in ln for ln in lines):
        body = "no_resolve: true\n" + body
    return body


def build_text_platforms(repo_root, work_dir):
    repo_root, work_dir = Path(repo_root), Path(work_dir)
    for path in sorted((repo_root / "Ruleset").glob("*.list")):
        fname = path.stem
        raw_text = read_text(path)
        lines = split_lines(raw_text)
        meta = parse_meta(work_dir / f"{fname}.meta")

        # mihomo
        body = join_lines(convert_mihomo(lines))
        write_text(repo_root / "mihomo" / f"{fname}.list",
                   render_header(fname, body, meta, is_yaml=False))
        # Egern
        body = convert_egern(lines)
        write_text(repo_root / "Egern" / f"{fname}.yaml",
                   render_header(fname, body, meta, is_yaml=True))
        # QuantumultX
        body = join_lines(convert_qx(lines, fname))
        write_text(repo_root / "QuantumultX" / f"{fname}.list",
                   render_header(fname, body, meta, is_yaml=False))
        # Surge：唯一支持 extended-matching 的平台，原样保留该选项
        write_text(repo_root / "Surge" / f"{fname}.list",
                   render_header(fname, raw_text, meta, is_yaml=False))
        # Loon
        body = join_lines(convert_loon(lines))
        write_text(repo_root / "Loon" / f"{fname}.list",
                   render_header(fname, body, meta, is_yaml=False))


PROVIDER_HEADER = [
    "# 由构建自动生成，勿手改（下次构建会覆盖）。",
    "# behavior 一律 classical：url 指向的 mihomo/*.list 是经典规则文本（带类型前缀）；",
    "# 标成 domain/ipcidr 会导致 mihomo 按裸域名/裸 CIDR 解析整行而静默失效。",
    "# 用法：把需要的条目粘进 mihomo 配置的 rule-providers: 下。",
    "rule-providers:",
]


def render_providers(set_names):
    """mihomo rule-provider 模板。url 指向的 mihomo/*.list 是经典规则文本，因此
    behavior 一律 classical（domain/ipcidr 会静默失效）；interval 43200 与仓库 12h
    更新节奏一致。"""
    lines = list(PROVIDER_HEADER)
    for name in set_names:
        lines += [
            f"  {name}:",
            "    type: http",
            "    behavior: classical",
            "    format: text",
            f'    url: "https://raw.githubusercontent.com/justin0406/Rules/main/mihomo/{name}.list"',
            f"    path: ./ruleset/{name}.list",
            "    interval: 43200",
        ]
    return "\n".join(lines) + "\n"


def build_providers(repo_root):
    repo_root = Path(repo_root)
    names = [p.stem for p in sorted((repo_root / "Ruleset").glob("*.list"))]
    write_text(repo_root / "providers" / "rule-providers.yaml", render_providers(names))


def render_sources_md(repo_root, work_dir):
    """singbox/SOURCES.md：.srs 是二进制带不了文本头，许可与来源单独落一份。"""
    repo_root, work_dir = Path(repo_root), Path(work_dir)
    lines = [
        "# sing-box rule-set 许可与来源",
        "",
        ".srs 是二进制，无法携带文本头，许可与来源在此单独列出。",
        "由构建自动生成，勿手改（下次构建会覆盖）。",
        "",
    ]
    for srs in sorted((repo_root / "singbox").glob("*.srs")):
        fname = srs.stem
        lines += [f"## {fname}", ""]
        meta = parse_meta(work_dir / f"{fname}.meta")
        if meta:
            licenses = sorted({lic for _, lic in meta}, key=_byte_key)
            lines.append("- 许可: " + "/".join(licenses))
            for url, lic in meta:
                lines.append(f"- 来源: {url} ({lic})")
        else:
            lines.append("- 许可: 未声明")
        lines.append("")
    return "\n".join(lines) + "\n"


def build_singbox(repo_root, work_dir, tool):
    """gen_singbox.convert 写 JSON → sing-box rule-set compile 出 .srs → SOURCES.md。"""
    repo_root, work_dir = Path(repo_root), Path(work_dir)
    singbox_dir = repo_root / "singbox"
    for path in sorted((repo_root / "Ruleset").glob("*.list")):
        payload, dropped = gen_singbox.convert(path)
        total = sum(len(values) for rule in payload["rules"] for values in rule.values())
        if not payload["rules"]:
            print(f"{path.stem}: 无可转换规则，跳过", file=sys.stderr)
            continue
        out_json = singbox_dir / f"{path.stem}.json"
        out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        detail = ""
        if dropped:
            detail = "  丢弃 " + ", ".join(f"{k}×{v}" for k, v in sorted(dropped.items()))
        print(f"{path.stem}: {total} 条{detail}")
        subprocess.run([str(tool), "rule-set", "compile", str(out_json),
                        "-o", str(singbox_dir / f"{path.stem}.srs")], check=True)
        out_json.unlink()
    write_text(singbox_dir / "SOURCES.md", render_sources_md(repo_root, work_dir))


def build_all(repo_root, work_dir, tool=None, summary_path=None):
    """完整流程（Merge.yml「Build platforms」步骤的入口）。"""
    repo_root, work_dir = Path(repo_root), Path(work_dir)
    if tool is None:
        tool = work_dir / "sing-box"
    if summary_path is None:
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    dropped = normalize_rules(repo_root / "Ruleset", work_dir, summary_path)
    init_platform_dirs(repo_root)
    build_text_platforms(repo_root, work_dir)
    build_providers(repo_root)
    build_singbox(repo_root, work_dir, tool)
    return dropped


def main():
    repo_root = Path(__file__).resolve().parent.parent
    work_dir = Path(os.environ.get("RUNNER_TEMP") or "/tmp") / "dl"
    tool = work_dir / "sing-box"
    if not os.access(str(tool), os.X_OK):
        print(f"::error::sing-box 工具不可用（{tool}），请先执行 scripts/install_singbox.sh")
        return 1
    build_all(repo_root, work_dir, tool)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

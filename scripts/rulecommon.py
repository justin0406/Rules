#!/usr/bin/env python3
"""跨平台共用的规则转换小工具（纯标准库）。

被 scripts/build_platforms.py 与 scripts/gen_singbox.py 共用：
  * glob2regex          DOMAIN-WILDCARD 的通配符转正则（三处手写实现收敛成这一份）
  * dedupe_preserve_order  保序去重（剥离 extended-matching / no-resolve 后重新去重）
  * split_lines / join_lines  按 awk 行语义读写规则文本
  * render_header / parse_meta  产物头部格式（与旧 scripts/rulehdr.sh 逐字节一致）
"""

from __future__ import annotations

import re

_ASCII_WS = " \t\r\n\v\f"
_NON_WS = re.compile(r"[^ \t\r\n\v\f]")


def glob2regex(pattern):
    """* -> .*，? -> .，其余正则元字符转义；整体加 ^...$ 锚定。"""
    out = []
    for ch in pattern:
        if ch == "*":
            out.append(".*")
        elif ch == "?":
            out.append(".")
        elif ch in ".^$|+()[]{}":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "^" + "".join(out) + "$"


def dedupe_preserve_order(items):
    seen, out = set(), []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def ascii_lower(text):
    """只把 ASCII A-Z 转小写（等价 LC_ALL=C 下 awk tolower）。"""
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in text)


def split_lines(data):
    """按 awk 记录语义切行：结尾换行不产生额外空记录，无尾换行时最后一段仍是一行。"""
    if not data:
        return []
    lines = data.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def join_lines(lines):
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def read_text(path):
    with open(path, "r", encoding="utf-8", errors="surrogateescape", newline="") as fh:
        return fh.read()


def write_text(path, text):
    with open(path, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
        fh.write(text)


def _byte_key(text):
    return text.encode("utf-8", "surrogateescape")


def rule_count(body, is_yaml=False):
    """头部「规则统计」：.yaml 数「  - 」列表项，.list 数含非空白字符的行。"""
    if is_yaml:
        return sum(1 for ln in body.split("\n") if ln.startswith("  - "))
    return sum(1 for ln in body.split("\n") if _NON_WS.search(ln))


def parse_meta(path):
    """读 $WORK/<集合>.meta（每行 <url>\\t<license>），返回 [(url, license), ...]。"""
    try:
        text = read_text(path)
    except FileNotFoundError:
        return []
    entries = []
    for line in split_lines(text):
        cols = line.split("\t")
        if len(cols) >= 2:
            entries.append((cols[0], cols[1]))
    return entries


def header_text(meta_entries):
    """「# 许可:」与「# 来源:」两段（与旧 rulehdr.sh header_text 一致）。"""
    if not meta_entries:
        return "# 许可: 未声明\n"
    licenses = sorted({lic for _, lic in meta_entries}, key=_byte_key)
    joined = "/".join(licenses)
    lines = [f"# 许可: {joined or '未声明'}", "# 来源:"]
    for url, lic in meta_entries:
        lines.append(f"#   - {url} ({lic})")
    return "\n".join(lines) + "\n"


def render_header(name, body, meta_entries, is_yaml=False):
    """给产物正文加头部（与旧 rulehdr.sh add_header 一致，逐字节等价）。"""
    cnt = rule_count(body, is_yaml)
    return (f"# 规则名称: {name}\n# 规则统计: {cnt}\n"
            + header_text(meta_entries) + "\n" + body)


def is_blank(line):
    return not line.strip(_ASCII_WS)

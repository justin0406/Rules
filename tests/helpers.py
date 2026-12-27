"""测试共用的小工具：把 scripts/ 加入 sys.path，并构造最小仓库夹具。"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

SETS = ["AI", "AppleCN", "AppleProxy", "CDN", "CN", "ChinaIP",
        "Direct", "GFW", "Speedtest", "TG"]


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def header(name, count, body, is_yaml=False):
    return (f"# 规则名称: {name}\n# 规则统计: {count}\n# 许可: MIT\n# 来源:\n"
            f"#   - https://example.com/{name} (MIT)\n\n{body}")


def providers_yaml(names=None):
    names = names or SETS
    out = ["# 由构建自动生成", "rule-providers:"]
    for name in names:
        out += [
            f"  {name}:",
            "    type: http",
            "    behavior: classical",
            "    format: text",
            f'    url: "https://raw.githubusercontent.com/justin0406/Rules/main/mihomo/{name}.list"',
            f"    path: ./ruleset/{name}.list",
            "    interval: 43200",
        ]
    return "\n".join(out) + "\n"


FAKE_SINGBOX = """#!/bin/sh
out=""
prev=""
for a in "$@"; do
  if [ "$prev" = "-o" ]; then out="$a"; fi
  prev="$a"
done
printf '%s\\n' '{"version":2,"rules":[{"domain":["a.com"]}]}' > "$out"
"""


def make_fake_singbox(work_dir):
    tool = Path(work_dir) / "sing-box"
    write(tool, FAKE_SINGBOX)
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return tool


def make_min_repo(root):
    """构造一个能通过 lint_repo 全部检查的最小产物仓库。"""
    root = Path(root)
    work = root.parent / (root.name + "-work")
    work.mkdir(parents=True, exist_ok=True)
    write(root / "README.md", "# Rules\n")
    write(root / "sources" / "sources.yaml", """schema: 1
upstreams:
  local:
    name: 本仓库
    license: "本仓库 (AGPL-3.0)"
    readme: false
sets:
""" + "".join(f"  {s}:\n    - local: sources/{s}.list\n      upstream: local\n" for s in SETS))
    for s in SETS:
        write(root / "sources" / f"{s}.list", "DOMAIN,a.com\n")
        write(root / "Surge" / f"{s}.list", header(s, 1, "DOMAIN,a.com\n"))
        write(root / "Loon" / f"{s}.list", header(s, 1, "DOMAIN,a.com\n"))
        write(root / "QuantumultX" / f"{s}.list", header(s, 1, f"HOST,a.com,{s}\n"))
        write(root / "mihomo" / f"{s}.list", header(s, 1, "DOMAIN,a.com\n"))
        write(root / "Egern" / f"{s}.yaml",
              header(s, 1, "domain_set:\n  - 'a.com'\n", is_yaml=True))
        write_bytes(root / "singbox" / f"{s}.srs", b"SRS\x02" + b"\x00" * 13)
    write(root / "providers" / "rule-providers.yaml", providers_yaml())
    make_fake_singbox(work)
    return root, work

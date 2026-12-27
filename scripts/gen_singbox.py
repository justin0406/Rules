#!/usr/bin/env python3
"""把归一化后的规则集转成 sing-box rule-set JSON（version 2）。

只做格式转换与桶内保序去重，不做能力裁剪决策：规则类型映射不上的（进程名、
UA、URL 正则）直接丢弃，并在 stderr 汇总每集合丢弃条数，方便核对产出规模。

用法：
    python3 scripts/gen_singbox.py <输入目录> <输出目录>

输入目录下的 *.list 每个产出一个同名 .json（sing-box rule-set 源格式）。
二进制 .srs 由调用方再用 `sing-box rule-set compile` 生成——这里不假设
sing-box 可执行文件存在，便于单测。glob→regex 与保序去重复用 rulecommon.py，
与文本平台保持同一份实现。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rulecommon import dedupe_preserve_order, glob2regex  # noqa: E402

# Surge 类型 -> sing-box rule-set 字段
SIMPLE = {
    "DOMAIN": "domain",
    "DOMAIN-SUFFIX": "domain_suffix",
    "DOMAIN-KEYWORD": "domain_keyword",
    "DOMAIN-REGEX": "domain_regex",
}

DROP_PREFIXES = ("PROCESS-NAME", "USER-AGENT", "URL-REGEX")


def convert(path):
    buckets = {}
    dropped = {}

    for raw in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        rtype, value = parts[0].upper(), parts[1]
        if not value:
            continue

        if rtype in SIMPLE:
            buckets.setdefault(SIMPLE[rtype], []).append(value)
        elif rtype == "DOMAIN-WILDCARD":
            buckets.setdefault("domain_regex", []).append(glob2regex(value))
        elif rtype in ("IP-CIDR", "IP-CIDR6", "IP6-CIDR"):
            buckets.setdefault("ip_cidr", []).append(value)
        elif rtype == "IP-ASN":
            # sing-box 1.14 的 rule-set 不认 ip_asn（仅 route rule 层支持），丢弃
            dropped[rtype] = dropped.get(rtype, 0) + 1
        elif rtype.startswith(DROP_PREFIXES):
            dropped[rtype] = dropped.get(rtype, 0) + 1
        else:
            dropped[rtype] = dropped.get(rtype, 0) + 1

    # 同一 field 桶内保序去重：剥离 no-resolve 后可能与已有 CIDR 重复，
    # 逻辑规则转换/不同顺序导入也应在进入 rule-set 前收敛为唯一值
    rules = [{field: dedupe_preserve_order(values)}
             for field, values in buckets.items() if values]
    return {"version": 2, "rules": rules}, dropped


def main():
    if len(sys.argv) != 3:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        print("用法: gen_singbox.py <输入目录> <输出目录>", file=sys.stderr)
        return 2

    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    dst.mkdir(parents=True, exist_ok=True)

    for path in sorted(src.glob("*.list")):
        payload, dropped = convert(path)
        total = sum(len(values) for rule in payload["rules"] for values in rule.values())
        if not payload["rules"]:
            print(f"{path.stem}: 无可转换规则，跳过", file=sys.stderr)
            continue
        out = dst / f"{path.stem}.json"
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        detail = ""
        if dropped:
            detail = "  丢弃 " + ", ".join(f"{k}×{v}" for k, v in sorted(dropped.items()))
        print(f"{path.stem}: {total} 条{detail}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

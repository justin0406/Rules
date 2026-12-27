#!/usr/bin/env python3
"""跨集合重叠分析（只读）。

三类问题，都会让「引用顺序」决定最终行为：

1. 跨集合重复：同一 (类型, 值) 出现在 >= 2 个集合，谁在前谁生效。
   同一集合内的重复（如 Surge 的 DOMAIN,x 与 DOMAIN,x,extended-matching 在
   剥掉修饰后同值）属于集合内部问题，不算跨集合重叠、不参与排序决策。
2. 后缀覆盖：集合 A 的精确域名，被集合 B 的 DOMAIN-SUFFIX 吞掉。
   典型是 AppleCN 的 apple.com 后缀吞掉 AppleProxy 的 testflight.apple.com。
   只统计多标签后缀；单标签后缀（de / ai / is 等 TLD 级条目）造成的覆盖
   是「过宽后缀」的派生噪声，单独计数、不混进顺序竞争基线。
3. 过宽后缀：单标签 DOMAIN-SUFFIX，一旦被引用会吞掉整个 TLD。

用法：
    python3 scripts/conflict.py Surge/*.list              # 人类可读
    python3 scripts/conflict.py --markdown Surge/*.list   # 写进 step summary

退出码恒为 0：这是报告，不是闸门。
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

DOMAIN_TYPES = ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "DOMAIN-WILDCARD")


def parse(path: Path) -> list[tuple[str, str, bool]]:
    """返回 [(类型大写, 值小写, 是否带 extended-matching)]，剥掉策略列。"""
    out: list[tuple[str, str, bool]] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        rtype, value = parts[0].upper(), parts[1]
        if not value or value.upper() in ("NO-RESOLVE",):
            continue
        extended = any(p == "extended-matching" for p in parts[2:])
        out.append((rtype, value.lower(), extended))
    return out


def suffix_chain(domain: str) -> list[str]:
    """a.b.c.com -> ['a.b.c.com', 'b.c.com', 'c.com', 'com']"""
    labels = domain.split(".")
    return [".".join(labels[i:]) for i in range(len(labels))]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--markdown", action="store_true")
    ap.add_argument("--max-rows", type=int, default=12)
    args = ap.parse_args()

    sets: dict[str, list[tuple[str, str, bool]]] = {}
    for path in args.files:
        sets[path.stem] = parse(path)

    # ---- 1. 跨集合精确重复 ------------------------------------------------
    # owners 按「集合名」去重：同一集合内出现多次（含 extended-matching 变体）
    # 只算集合内部重复，不算跨集合重叠
    owners: dict[tuple[str, str], set[str]] = defaultdict(set)
    for name, rules in sets.items():
        for rtype, value, _ext in rules:
            owners.setdefault((rtype, value), set()).add(name)
    dupes = {rule: names for rule, names in owners.items() if len(names) > 1}
    dup_by_pair: dict[tuple[str, ...], int] = defaultdict(int)
    dup_samples: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for (rtype, value), names in dupes.items():
        key = tuple(sorted(names))
        dup_by_pair[key] += 1
        if len(dup_samples[key]) < 3:
            dup_samples[key].append(f"{rtype},{value}")

    # ---- 2. 后缀覆盖 -------------------------------------------------------
    # 每个集合的后缀表：suffix -> 该集合里的完整规则值
    suffix_maps: dict[str, set[str]] = {}
    for name, rules in sets.items():
        suffix_maps[name] = {v for t, v, _ext in rules if t == "DOMAIN-SUFFIX"}
    all_suffixes: dict[str, list[str]] = defaultdict(list)
    for name, suffixes in suffix_maps.items():
        for s in suffixes:
            all_suffixes[s].append(name)

    cover_by_pair: dict[tuple[str, str], int] = defaultdict(int)
    cover_samples: dict[tuple[str, str], list[str]] = defaultdict(list)
    # 单标签后缀（过宽后缀）造成的覆盖单独累计，不计入顺序竞争基线
    wide_cover_by_pair: dict[tuple[str, str], int] = defaultdict(int)
    for name, rules in sets.items():
        for rtype, value, _ext in rules:
            if rtype != "DOMAIN" or not value:
                continue
            for suffix in suffix_chain(value):
                for owner in all_suffixes.get(suffix, ()):
                    if owner == name:
                        continue
                    pair = (owner, name)  # owner 的后缀吞掉 name 的精确域名
                    if "." not in suffix:
                        wide_cover_by_pair[pair] += 1
                        continue
                    cover_by_pair[pair] += 1
                    if len(cover_samples[pair]) < 3:
                        cover_samples[pair].append(f"{value} ← {owner}:{suffix}")

    total_cover = sum(cover_by_pair.values())
    total_wide_cover = sum(wide_cover_by_pair.values())
    total_dupe = sum(dup_by_pair.values())

    # ---- 3. 过宽后缀 -------------------------------------------------------
    # 单标签（de / ai / is）后缀会把整个 TLD 吞掉，
    # 一旦集合被引用，受害面远超「集合重叠」，单独告警。
    # 只算单标签：`t.co`、`t.me` 这类短域名是正常规则，不该混进来。
    wide: list[tuple[str, str]] = []
    for name, suffixes in suffix_maps.items():
        for s in suffixes:
            if len(s.split(".")) == 1:
                wide.append((name, s))
    wide.sort()

    # ---- 输出 --------------------------------------------------------------
    lines: list[str] = []
    if args.markdown:
        lines.append("## 跨集合重叠分析")
        lines.append("")
        lines.append(
            f"- 精确重复：**{total_dupe}** 组（同一 类型+值 出现在 ≥2 个集合；"
            "同集合内 extended-matching 变体不重复计）"
        )
        lines.append(
            f"- 后缀覆盖：**{total_cover}** 条精确域名被其它集合的多标签后缀吞掉"
        )
        lines.append(
            f"- 单标签后缀派生覆盖：**{total_wide_cover}** 条"
            "（源头是「过宽后缀」，属派生噪声，不计入顺序竞争基线）"
        )
        lines.append(
            f"- 过宽后缀：**{len(wide)}** 条（单标签后缀，会吞掉整个 TLD）"
        )
        lines.append("")
        if wide:
            lines.append("### 过宽后缀（引用该集合前务必确认）")
            lines.append("")
            lines.append("| 集合 | 后缀 |")
            lines.append("|---|---|")
            by_set: dict[str, list[str]] = defaultdict(list)
            for name, s in wide:
                by_set[name].append(s)
            for name, items in sorted(by_set.items()):
                lines.append(f"| {name} | {', '.join(items[:40])}{' …' if len(items) > 40 else ''} |")
            lines.append("")
        if dup_by_pair:
            lines.append("### 精确重复（按集合对）")
            lines.append("")
            lines.append("| 集合组合 | 条数 | 示例 |")
            lines.append("|---|---:|---|")
            for pair, count in sorted(dup_by_pair.items(), key=lambda kv: -kv[1])[
                : args.max_rows
            ]:
                lines.append(
                    f"| {' + '.join(pair)} | {count} | {', '.join(dup_samples[pair])} |"
                )
            lines.append("")
        if cover_by_pair:
            lines.append("### 后缀覆盖（前者吞掉后者，仅多标签后缀）")
            lines.append("")
            lines.append("| 后缀所在集合 → 被吞集合 | 条数 | 示例 |")
            lines.append("|---|---:|---|")
            for pair, count in sorted(cover_by_pair.items(), key=lambda kv: -kv[1])[
                : args.max_rows
            ]:
                lines.append(
                    f"| {pair[0]} → {pair[1]} | {count} | {', '.join(cover_samples[pair])} |"
                )
            lines.append("")
    else:
        print(
            f"精确重复 {total_dupe} 组 / 后缀覆盖 {total_cover} 条 / "
            f"单标签后缀派生覆盖 {total_wide_cover} 条 / 过宽后缀 {len(wide)} 条\n"
        )
        if wide:
            print("== 过宽后缀 ==")
            by_set: dict[str, list[str]] = defaultdict(list)
            for name, s in wide:
                by_set[name].append(s)
            for name, items in sorted(by_set.items()):
                print(f"  {name:12s} {len(items):3d}  {', '.join(items[:12])}{' …' if len(items) > 12 else ''}")
        if dup_by_pair:
            print("== 精确重复 ==")
            for pair, count in sorted(dup_by_pair.items(), key=lambda kv: -kv[1])[
                : args.max_rows
            ]:
                print(f"  {' + '.join(pair):40s} {count:6d}  {dup_samples[pair][0]}")
        if cover_by_pair:
            print("\n== 后缀覆盖（仅多标签后缀）==")
            for pair, count in sorted(cover_by_pair.items(), key=lambda kv: -kv[1])[
                : args.max_rows
            ]:
                print(f"  {pair[0]} → {pair[1]:20s} {count:6d}  {cover_samples[pair][0]}")

    if args.markdown:
        sys.stdout.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

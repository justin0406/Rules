#!/usr/bin/env bash
# Job summary 渲染 —— Merge.yml 的「Job summary」步骤（if: always()）调用
# 在仓库根目录执行（与原先 `cd repo` 后的路径一致），追加写 GITHUB_STEP_SUMMARY。
set -euo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
WORK="${RUNNER_TEMP:-/tmp}/dl"
S="${GITHUB_STEP_SUMMARY:?GITHUB_STEP_SUMMARY 未设置}"
cd "$REPO_ROOT"

{
  echo "## Rules 构建摘要"
  echo ""
  if [[ -s "$WORK/degraded.md" ]]; then
    echo "### ⚠️ 上游降级"
    echo ""
    cat "$WORK/degraded.md"
    echo ""
  else
    echo "✅ 全部上游源抓取成功"
    echo ""
  fi

  echo "### 各集合条目数"
  echo ""
  echo "| 集合 | Surge | mihomo | Egern | Loon | QuantumultX | Δ Surge |"
  echo "|---|---:|---:|---:|---:|---:|---:|"
  for f in Surge/*.list; do
    name=$(basename "$f" .list)
    row="| $name"
    for p in Surge mihomo Egern Loon QuantumultX; do
      if [[ "$p" == "Egern" ]]; then
        c=$(grep -c '^  - ' "Egern/$name.yaml" || true)
      else
        c=$(grep -vcE '^[[:space:]]*(#.*)?$' "$p/$name.list" || true)
      fi
      row="$row | ${c:-0}"
    done
    delta=$(awk -F'\t' -v k="Surge" -v n="$name.list" \
              '$1 == k && $2 == n && $3 != "" { print $4 - $3 }' "$WORK/deltas.tsv" 2>/dev/null || true)
    if [[ -n "${delta:-}" ]]; then
      if [[ "$delta" -gt 0 ]]; then delta="+$delta"; fi
      row="$row | $delta |"
    else
      row="$row | - |"
    fi
    echo "$row"
  done

  echo ""
  echo "### 平台合计"
  echo ""
  echo "| 平台 | 规则条目 | 文件数 |"
  echo "|---|---:|---:|"
  for p in Surge mihomo Egern Loon QuantumultX; do
    if [[ "$p" == "Egern" ]]; then
      tot=$(cat Egern/*.yaml | grep -c '^  - ' || true)
    else
      tot=$(cat "$p"/*.list | grep -vcE '^[[:space:]]*(#.*)?$' || true)
    fi
    cnt=$(find "$p" -maxdepth 1 -type f 2>/dev/null | wc -l | tr -d ' ')
    echo "| $p | ${tot:-0} | $cnt |"
  done

  echo ""
  echo "### 上游快照"
  echo ""
  printf '%s\n' '```'   # 反引号必须单引号包住：双引号里会被当成命令替换
  if [[ -f .github/upstream-cache/manifest.tsv ]]; then
    awk -F'\t' '{ printf "%-8s %-44s %s\n", $4, $3, $2 }' \
      .github/upstream-cache/manifest.tsv
  else
    echo "(无)"
  fi
  printf '%s\n' '```'
} >> "$S"

#!/usr/bin/env bash
# 确保当前 python3 能 import yaml —— 由 Merge.yml 的 run 块以 `. repo/scripts/ensure_pyyaml.sh` 引用
#
# 不用运行期 pip 装未固定版本的包（供应链风险、os.system 还会吞掉失败，F-02）。
# ubuntu-24.04 runner 的系统包 python3-yaml 随镜像固定；缺失时才走 apt 安装并显式报错。
if ! python3 -c 'import yaml' >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-yaml
  fi
fi
if ! python3 -c 'import yaml' >/dev/null 2>&1; then
  echo "::error::构建脚本（fetch_sources.py / lint_artifacts.py）需要 PyYAML：CI 由 apt 安装 python3-yaml，本地请先安装 python3-yaml / pyyaml"
  exit 1
fi

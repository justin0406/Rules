#!/usr/bin/env bash
# 安装（或复用）固定版本 sing-box —— Merge.yml 的「Install sing-box」步骤调用
#
# 供应链完整性（F-08）：固定 4 个平台官方 release 资产的 sha256。
# 官方 v1.14.8 release 未提供 checksums 文件（资产清单里没有校验和），
# 因此在此写死 2026-12-27 从官方 release 下载后计算的摘要；
# 升级 SINGBOX_VERSION 时必须同步更新这 4 个摘要（以及 ci.yml 的 linux-amd64 摘要）。
set -euo pipefail

SINGBOX_VERSION=1.14.8
WORK="${RUNNER_TEMP:-/tmp}/dl"
TOOL="$WORK/sing-box"

# 按平台取资产：CI 是 linux-amd64，本地复跑（scripts/verify.sh）可能是 macOS arm64。
# 判据用「能不能跑且版本一致」而不是「文件在不在」——RUNNER_TEMP 复用时可能残留
# 上一次架构或旧版本的二进制，只判存在会拿到跑不动/不一致的文件。
TOOL_VERSION=""
if [[ -x "$TOOL" ]]; then
  TOOL_VERSION=$("$TOOL" version 2>/dev/null || true)
fi
if [[ "$TOOL_VERSION" != *"version ${SINGBOX_VERSION}"* ]]; then
  case "$(uname -s)/$(uname -m)" in
    Linux/x86_64)
      PLAT=linux-amd64
      EXPECTED_SHA256=6e8f1df4be5a483351e55a2e6ab24e21b7a2c804d2d787a7899c7a969ee9f9b7
      ;;
    Linux/aarch64)
      PLAT=linux-arm64
      EXPECTED_SHA256=26f6c5b2d0b5aa6d7397e55dfe594bdcd4cdb2a40e196bbe01c2acacd111fd70
      ;;
    Darwin/arm64)
      PLAT=darwin-arm64
      EXPECTED_SHA256=89026ec3dc441b8d0c78f2ca80c7d01629e89b389324eec21d1273902ce564f6
      ;;
    Darwin/x86_64)
      PLAT=darwin-amd64
      EXPECTED_SHA256=9b17083faf6a9641653f2ad40e21397061cff2268b2d6937b36406f37d26dad7
      ;;
    *)
      echo "::error::不支持的平台 $(uname -s)/$(uname -m)"
      exit 1
      ;;
  esac
  mkdir -p "$WORK"
  SB_TARBALL="$WORK/sing-box.tar.gz"
  curl -fsSL --retry 3 --retry-delay 2 --retry-connrefused \
    --connect-timeout 10 --max-time 60 --max-filesize 67108864 \
    --proto '=https' --proto-redir '=https' --max-redirs 3 \
    -o "$SB_TARBALL" \
    "https://github.com/SagerNet/sing-box/releases/download/v${SINGBOX_VERSION}/sing-box-${SINGBOX_VERSION}-${PLAT}.tar.gz"
  if command -v sha256sum >/dev/null 2>&1; then
    ACTUAL_SHA256=$(sha256sum "$SB_TARBALL" | awk '{print $1}')
  else
    ACTUAL_SHA256=$(shasum -a 256 "$SB_TARBALL" | awk '{print $1}')
  fi
  if [[ "$ACTUAL_SHA256" != "$EXPECTED_SHA256" ]]; then
    echo "::error::sing-box ${SINGBOX_VERSION} (${PLAT}) sha256 校验失败：期望 ${EXPECTED_SHA256}，实际 ${ACTUAL_SHA256}"
    exit 1
  fi
  rm -rf "$WORK/sing-box-${SINGBOX_VERSION}-${PLAT}"
  tar xzf "$SB_TARBALL" -C "$WORK"
  install -m 0755 "$WORK/sing-box-${SINGBOX_VERSION}-${PLAT}/sing-box" "$TOOL"
  rm -f "$SB_TARBALL"
fi
"$TOOL" version

#!/usr/bin/env bash
# 推送前本地验证：静态检查 + 完整构建 + 产物变更统计
#
#   用法：scripts/verify.sh [-k] [-q] [--offline]
#     -k        保留临时目录（排查用，结束时打印路径）
#     -q        只打印结论，不打印每个步骤的日志
#     --offline 离线模式：上游规则源不出网，curl 由本地替身接管，直接从
#               .github/upstream-cache 快照「应答」；此时任何产物（含 manifest）
#               与 HEAD 不一致都会以非零退出（CI 的字节级一致闸门）。
#               sing-box 工具：若设置 VERIFY_SINGBOX_TARBALL 指向官方 tarball
#               则完全离线（推荐，CI 用此方式）；未设置时仅 sing-box 下载走真实 curl。
#
# 做的事：
#   1. 静态检查：actionlint（含 run 块 shellcheck）、bash -n、shellcheck scripts/*.sh、
#      python3 -m py_compile scripts/*.py、tests/ 单元测试（unittest discover）
#   2. 把仓库复制到临时目录，用 PyYAML 解析 Merge.yml 并按顺序本地跑一遍各 run 步骤
#      （RUNNER_TEMP 隔离在临时目录内，不再共用全局 /tmp/dl）
#   3. 报告「这次构建会产生哪些产物变更」——等于 CI 推上去会提交什么
#
# 全程不碰当前工作区：构建在临时副本里进行，失败也不会留下半成品。

set -euo pipefail

KEEP=0
QUIET=0
OFFLINE=0
REST_ARGS=()
for arg in "$@"; do
  case "$arg" in
    --offline) OFFLINE=1 ;;
    *) REST_ARGS+=("$arg") ;;
  esac
done
# 兼容空数组（bash 4.3 及以下 set -u 对 "${arr[@]}" 的处理）
set -- ${REST_ARGS[@]+"${REST_ARGS[@]}"}
while getopts "kqh" opt; do
  case "$opt" in
    k) KEEP=1 ;;
    q) QUIET=1 ;;
    h) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) exit 2 ;;
  esac
done

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$REPO_DIR"

say() { printf '%s\n' "$*"; }
hr() { printf '%s\n' "────────────────────────────────────────────────────────────"; }
step() { hr; say "$*"; }

# ── 0. 环境自检 ──────────────────────────────────────────────────────────
pick_bash() {
  local candidate
  for candidate in "${BASH_VERIFY:-}" /opt/homebrew/bin/bash /usr/local/bin/bash "$(command -v bash)"; do
    [[ -n "$candidate" && -x "$candidate" ]] || continue
    # 单引号是故意的：${BASH_VERSINFO...} 要延迟到候选 bash 里展开
    # shellcheck disable=SC2016
    if "$candidate" -c '[[ ${BASH_VERSINFO[0]} -ge 4 ]]' 2>/dev/null; then
      printf '%s' "$candidate"; return 0
    fi
  done
  return 1
}

BASH_BIN=$(pick_bash) || {
  say "错误：需要 bash 4.3+（Merge 下载步骤使用 wait -n；CI 使用 ubuntu-24.04 自带的 bash 5.x）。"
  say "  macOS 自带的是 3.2，请先安装：brew install bash"
  exit 1
}
# shellcheck disable=SC2016
BASH_VER=$("$BASH_BIN" -c 'printf "%s.%s.%s" "${BASH_VERSINFO[@]:0:3}"')

MISSING=()
command -v actionlint >/dev/null 2>&1 || MISSING+=("actionlint")
command -v shellcheck >/dev/null 2>&1 || MISSING+=("shellcheck")
command -v curl >/dev/null 2>&1 || MISSING+=("curl")
if [[ ${#MISSING[@]} -gt 0 ]]; then
  say "错误：缺少依赖：${MISSING[*]}"
  say "  安装：brew install ${MISSING[*]}"
  exit 1
fi

OTHER_PY=""
if ! python3 -c 'import yaml' >/dev/null 2>&1; then
  # Lint 步骤需要 PyYAML；没有就建个临时 venv 顶上去
  TMP_VENV=$(mktemp -d)/venv
  if python3 -m venv "$TMP_VENV" >/dev/null 2>&1 &&
     "$TMP_VENV/bin/pip" install -q pyyaml >/dev/null 2>&1; then
    OTHER_PY="$TMP_VENV/bin"
  else
    say "错误：Lint 步骤需要 PyYAML，且自动安装失败。"
    say "  手动：python3 -m pip install --user pyyaml"
    exit 1
  fi
fi

PY3="python3"
if [[ -n "$OTHER_PY" ]]; then PY3="$OTHER_PY/python3"; fi

REAL_CURL=$(command -v curl)

say "bash        $BASH_VER  ($BASH_BIN)"
say "actionlint  $(actionlint -version | head -1)"
say "shellcheck  $(shellcheck -V | awk -F': ' '/version:/{print $2}')"
[[ -n "$OTHER_PY" ]] && say "python      PyYAML venv: $OTHER_PY"
[[ "$OFFLINE" == "1" ]] && say "模式        --offline（上游源走本地快照，不由网络下载）"

# ── 1. 静态检查 ────────────────────────────────────────────────────────────
step "1/3  静态检查（workflow / shell / python）"
LINT_OUT=$(actionlint -no-color .github/workflows/*.yml 2>&1) || {
  say "$LINT_OUT"
  say ""
  say "❌ workflow 校验未通过，先修掉上面的问题"
  exit 1
}
[[ -n "$LINT_OUT" ]] && say "$LINT_OUT"
say "✅ actionlint + shellcheck（run 块）零问题"

# 对独立脚本跑 shellcheck：覆盖 workflow 之外的 scripts/*.sh（含 ensure_pyyaml / install_singbox / job_summary / verify.sh）
SC_OUT=$(shellcheck scripts/*.sh 2>&1) || {
  say "$SC_OUT"
  say ""
  say "❌ shellcheck scripts/*.sh 未通过"
  exit 1
}
[[ -n "$SC_OUT" ]] && say "$SC_OUT"
say "✅ shellcheck scripts/*.sh 零问题"

# bash 语法检查（不上 shellcheck 的语法层）
for sh in scripts/*.sh; do
  bash -n "$sh"
done
say "✅ bash -n scripts/*.sh 通过"

# py_compile 会写 scripts/__pycache__：编译后立刻清掉，保证工作区干净
if ! PY_OUT=$(python3 -m py_compile scripts/*.py 2>&1); then
  rm -rf scripts/__pycache__
  say "$PY_OUT"
  say "❌ py_compile scripts/*.py 未通过"
  exit 1
fi
rm -rf scripts/__pycache__
say "✅ py_compile scripts/*.py 通过"

# 单元测试（tests/，纯 unittest；不写 __pycache__）
if [[ -d tests ]]; then
  if ! TEST_OUT=$(PYTHONDONTWRITEBYTECODE=1 "$PY3" -m unittest discover -s tests -q 2>&1); then
    rm -rf tests/__pycache__ scripts/__pycache__
    say "$TEST_OUT"
    say "❌ tests/ 单元测试未通过"
    exit 1
  fi
  rm -rf tests/__pycache__ scripts/__pycache__
  say "✅ unittest tests/ 通过"
fi

# ── 2. 临时副本里按顺序跑构建步骤 ─────────────────────────────────────────
step "2/3  本地构建"
WORK_ROOT=$(mktemp -d)
cleanup() {
  rm -rf "$REPO_DIR/scripts/__pycache__" "$REPO_DIR/tests/__pycache__"
  if [[ "$KEEP" == "1" ]]; then
    say ""
    say "临时目录已保留：$WORK_ROOT"
  else
    rm -rf "$WORK_ROOT"
  fi
}
trap cleanup EXIT

COPY="$WORK_ROOT/repo"
mkdir -p "$COPY"
# 复制工作区（含 .git：Lint 步骤要 git show HEAD:<path> 做回归比对）
tar -C "$REPO_DIR" -cf - --exclude=.DS_Store . 2>/dev/null | tar -C "$COPY" -xf -
# 副本里把当前改动固化成一个提交，之后 git status 就只剩「本次构建产生的变化」
# 先 add -A：git commit -am 不含未跟踪文件，新增文件会被误报成「有变化」
git -C "$COPY" add -A >/dev/null 2>&1 || true
git -C "$COPY" -c user.name=verify -c user.email=verify@local \
  commit -q --allow-empty -m "verify baseline" >/dev/null 2>&1 || true

# 从 Merge.yml 抽出各步骤的 run 块（YAML 解析；跳过 checkout / push / 清理运行记录）
"$PY3" - "$COPY" "$WORK_ROOT/steps.sh" <<'PY'
import sys, yaml

repo, out = sys.argv[1], sys.argv[2]
with open(f"{repo}/.github/workflows/Merge.yml", encoding="utf-8") as fh:
    wf = yaml.safe_load(fh)
steps = wf["jobs"]["Build"]["steps"]
SKIP = {"Checkout Repository", "Push Update", "Cleanup Workflow"}
with open(out, "w", encoding="utf-8") as f:
    for step in steps:
        name = step.get("name", "")
        if name in SKIP or "run" not in step:
            continue
        f.write(f"# ==== {name}\n")
        # CI 里每个 step 是独立 shell，起点都是工作区根；拼成单个脚本后
        # 前面步骤的 `cd repo` 会泄漏，这里显式复位，否则后续步骤路径全错
        f.write('cd "$(cd "$(dirname "$0")" && pwd)"\n')
        f.write(step["run"].rstrip("\n") + "\n")
PY

# workflow 里有「必须在 Rules 仓库运行」的护栏，这里按 origin 推断 owner/repo
DETECTED_REPO="local/Rules"
if remote_url=$(git config --get remote.origin.url 2>/dev/null) && [[ -n "$remote_url" ]]; then
  detected=$(printf '%s' "$remote_url" \
    | sed -e 's|^[a-z]*://||' -e 's|^git@[^:]*:||' -e 's|^[^/]*/||' -e 's|\.git$||' -e 's|^/*||')
  [[ "$detected" == */* ]] && DETECTED_REPO="$detected"
fi

# 离线模式：在临时目录里放一个 curl 替身并前置到 PATH。
# 不影响真实工作区，也不改 workflow 本身。
if [[ "$OFFLINE" == "1" ]]; then
  STUB_DIR="$WORK_ROOT/offline-bin"
  mkdir -p "$STUB_DIR"
  cat > "$STUB_DIR/curl" <<'STUB'
#!/usr/bin/env bash
# 离线构建用 curl 替身（仅由 scripts/verify.sh --offline 注入 PATH 最前面）
#   * 上游规则源 URL：从 .github/upstream-cache 里按与 Merge.yml 相同的 slug 规则
#     找快照，复制到 -o 指定的输出文件并返回 0（模拟「抓取成功且内容未变」）
#   * SagerNet/sing-box 资产：VERIFY_SINGBOX_TARBALL 存在则直接复制；
#     否则回退到真实 curl（仅此一个 URL 允许联网）
set -u
ORIG_ARGS=("$@")
out="" url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o|--output) out="$2"; shift 2 ;;
    --proto|--proto-redir|--max-redirs|--max-filesize|--connect-timeout|--max-time|--retry|--retry-delay|--retry-max-time|-H|--header)
      shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
if [ -z "$out" ] || [ -z "$url" ]; then
  echo "offline-curl stub: 无法解析参数: ${ORIG_ARGS[*]}" >&2
  exit 2
fi
case "$url" in
  *SagerNet/sing-box/releases/download/*)
    if [ -n "${VERIFY_SINGBOX_TARBALL:-}" ] && [ -f "$VERIFY_SINGBOX_TARBALL" ]; then
      cp "$VERIFY_SINGBOX_TARBALL" "$out"
      exit 0
    fi
    if [ -n "${VERIFY_REAL_CURL:-}" ]; then
      exec "$VERIFY_REAL_CURL" "${ORIG_ARGS[@]}"
    fi
    echo "offline-curl stub: 未提供 VERIFY_SINGBOX_TARBALL，且无真实 curl 可回退" >&2
    exit 22
    ;;
esac
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
CACHE_DIR="$SCRIPT_DIR/../repo/.github/upstream-cache"
base=$(printf '%s' "$url" | sed -e 's/[?#].*$//' -e 's|.*/||' \
  -e 's/\.[A-Za-z0-9]*$//' -e 's/[^A-Za-z0-9._-]/_/g')
[ -n "$base" ] || base="source"
if command -v sha256sum >/dev/null 2>&1; then
  h=$(printf '%s' "$url" | sha256sum | cut -c1-8)
else
  h=$(printf '%s' "$url" | shasum -a 256 | cut -c1-8)
fi
snapshot="$CACHE_DIR/$base-$h.txt"
if [ ! -f "$snapshot" ]; then
  echo "offline-curl stub: 没有对应快照: $url ($snapshot)" >&2
  exit 22
fi
cp "$snapshot" "$out"
exit 0
STUB
  chmod +x "$STUB_DIR/curl"
fi

SUMMARY_FILE="$WORK_ROOT/summary.md"
: > "$SUMMARY_FILE"
START=$(date +%s)
LOG="$WORK_ROOT/build.log"
set +e
(
  cd "$WORK_ROOT"   # 步骤里的路径都以 repo/ 开头，工作区根目录下一层才是克隆
  if [[ "$OFFLINE" == "1" ]]; then
    export PATH="$STUB_DIR:$PATH"
    export VERIFY_REAL_CURL="$REAL_CURL"
  fi
  export PATH="${OTHER_PY:+$OTHER_PY:}$PATH"
  # 关键隔离（F-12）：所有步骤的 WORK="${RUNNER_TEMP:-/tmp}/dl" 都落进本次临时目录，
  # 不再共用全局 /tmp/dl，并发/连续本地验证互不干扰，退出时随 WORK_ROOT 一起清理
  export RUNNER_TEMP="$WORK_ROOT/tmp"
  mkdir -p "$RUNNER_TEMP"
  export GITHUB_REPOSITORY="${GITHUB_REPOSITORY:-$DETECTED_REPO}"
  export GITHUB_STEP_SUMMARY="$SUMMARY_FILE"
  export TZ=Asia/Shanghai LC_ALL=C   # 与 workflow 的 env 保持一致
  "$BASH_BIN" "$WORK_ROOT/steps.sh"
) > "$LOG" 2>&1
BUILD_RC=$?
set -e
ELAPSED=$(( $(date +%s) - START ))

if [[ "$BUILD_RC" -ne 0 ]]; then
  say "❌ 构建失败（${ELAPSED}s），最后 30 行日志："
  tail -30 "$LOG" | sed 's/^/    /'
  exit 1
fi
say "✅ 构建通过（${ELAPSED}s）"
if [[ "$QUIET" == "0" ]]; then
  grep -E '::(warning|notice)::' "$LOG" | sed 's/^/    /' || true
fi

# ── 3. 产物变更统计 ───────────────────────────────────────────────────────
step "3/3  产物变更（= 推送后 CI 会提交的内容）"
CHANGED=$(git -C "$COPY" status --porcelain -- Surge Loon QuantumultX mihomo Egern singbox providers .github/upstream-cache | wc -l | tr -d ' ')
if [[ "$CHANGED" == "0" ]]; then
  say "0 个文件 —— 产物与当前提交完全一致，推送后不会产生新提交"
else
  say "$CHANGED 个文件有变化："
  git -C "$COPY" status --porcelain -- Surge Loon QuantumultX mihomo Egern singbox providers .github/upstream-cache \
    | sed 's/^/    /' | head -30
  if [[ "$CHANGED" -gt 30 ]]; then
    say "    …（共 $CHANGED 个）"
  fi
  say ""
  say "各集合条目数（Surge / mihomo / Egern / Loon / QuantumultX / ΔSurge）："
  sed -n '/各集合条目数/,/平台合计/p' "$SUMMARY_FILE" \
    | grep -E '^\| (AI|AppleCN|AppleProxy|CDN|CN|ChinaIP|Direct|GFW|Speedtest|TG) ' \
    | sed 's/^/    /' || true
fi
if [[ "$OFFLINE" == "1" && "$CHANGED" != "0" ]]; then
  say ""
  say "❌ --offline 闸门：离线重建产物与 HEAD 不一致（要求字节级一致）"
  exit 1
fi
# 只认上游降级那一条：Lint 自己也会打 ::warning::（单标签后缀、一次性豁免），
# 把它们算成「上游不可用」会让人白查一遍
if grep -q '个上游源不可用' "$LOG"; then
  say ""
  say "⚠️  有上游源不可用，已沿用历史快照（详见上面输出）"
fi

hr
say "结论：静态检查、lint 与构建均通过。"

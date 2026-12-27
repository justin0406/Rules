# Rules

多平台分流规则集。由 GitHub Actions 每日两次（UTC 00:05 / 12:05）从上游源自动聚合 → 标准化 → 去重排序 → 转换为各客户端格式。

产物覆盖 6 个平台 × 10 个集合：Surge / Loon / QuantumultX / mihomo / Egern 五个文本平台各 10 个文件（带 `# 规则名称` / `# 规则统计` / `# 许可` / `# 来源` 头部），sing-box 为 10 个二进制 `.srs` 规则集与 1 份 `SOURCES.md`。

## 订阅地址

```
https://raw.githubusercontent.com/justin0406/Rules/main/<平台>/<集合>.<后缀>
```

raw.githubusercontent.com 在部分网络下不可直连，可用 jsDelivr 镜像（同一内容，按分支缓存）：

```
https://cdn.jsdelivr.net/gh/justin0406/Rules@main/<平台>/<集合>.<后缀>
```

| 平台 | 目录 | 后缀 |
|---|---|---|
| Surge | `Surge/` | `.list` |
| Loon | `Loon/` | `.list` |
| QuantumultX | `QuantumultX/` | `.list` |
| mihomo | `mihomo/` | `.list` |
| sing-box | `singbox/` | `.srs` |
| Egern | `Egern/` | `.yaml` |

规则集合（10 个）：`AI` `AppleCN` `AppleProxy` `CDN` `CN` `ChinaIP` `Direct` `GFW` `Speedtest` `TG`

例：`https://raw.githubusercontent.com/justin0406/Rules/main/Surge/AI.list`

### 集合规模与构成（2026-12-27 实测值）

| 集合 | 条目数 | 说明 |
|---|---:|---|
| `ChinaIP` | 5,810 | 中国大陆 IPv4/IPv6 网段 |
| `Speedtest` | 19,385 | 各国 ISP 测速端点，**95.9% 来自 kelee 的 `SpeedtestInternational.lsr`**（其中 81.9% 为该源独有，其余与 skk 重合）。只为常规测速需求可跳过此集合 |
| `GFW` | 8,318 | 常见被墙域名 |
| `CDN` | 4,792 | 全球 CDN 域名；约 1/3 在国内直连不可达（见 `Direct-CDN`） |
| `Direct` | 2,423 | 直连集合，含 skk 上游 + 本仓库本地源 |
| `CN` | 885 | 国内常用域名 |
| `AI` | 766 | AI 服务域名（走代理） |
| `AppleCN` | 297 | Apple 中国区服务 |
| `AppleProxy` | 43 | Apple 需代理的服务（Private Relay / News 等） |
| `TG` | 32 | Telegram |

## 平台能力差异

各平台支持的规则类型不同，构建时按平台裁剪/改写。下表经产物审计确认（非照抄文档）：

| 规则类型 | Surge | Loon | QuantumultX | mihomo | Egern |
|---|:--:|:--:|:--:|:--:|:--:|
| `DOMAIN` / `DOMAIN-SUFFIX` / `DOMAIN-KEYWORD` | ✅ | ✅ | ✅¹ | ✅ | ✅ |
| `DOMAIN-WILDCARD` | ✅ | ✅ | ✅¹ | ✅² | ✅³ |
| `IP-CIDR` / `IP-CIDR6` / `no-resolve` | ✅ | ✅ | ✅⁴ | ✅ | ✅⁵ |
| `IP-ASN` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `GEOIP` | ✅ | ✅ | ✅ | ✅ | ✅⁶ |
| `PROCESS-NAME` | ✅ | ✅⁷ | ❌ | ✅ | ❌ |
| `USER-AGENT` | ✅ | ✅ | ✅⁸ | ❌ | ✅ |
| `URL-REGEX` | ✅ | ✅ | ❌ | ❌ | ✅ |
| `AND` / `OR` / `NOT` | ✅ | ✅ | ❌ | ✅ | ❌⁹ |
| `extended-matching`（Surge 专有） | ✅ | ❌ | ❌ | ❌ | ❌ |

¹ QuantumultX 用 `HOST` / `HOST-SUFFIX` / `HOST-KEYWORD` / `HOST-WILDCARD` 命名，构建时自动改写。
² mihomo 支持 `DOMAIN-WILDCARD`，但构建时仍把含 `?` 的转为 `DOMAIN-REGEX`（语义等价，且兼容只认 `*` 的旧版本）。
³ Egern 的 `domain_wildcard_set` 官方仅以 `*` 示例，含 `?` 的条目转为 `domain_regex_set`。
⁴ QuantumultX 不支持 `no-resolve`，构建时移除；`IP-CIDR6` 改写为 `IP6-CIDR`。
⁵ Egern 用顶层 `no_resolve: true`，仅对 IP 类规则生效。
⁶ Egern 的 `geoip_set` 已映射支持；本次产物中无 GEOIP 条目，故未实际产出，表格按构建逻辑标注。
⁷ Loon 的进程规则仅在 macOS 生效，iOS / tvOS 会忽略。
⁸ QuantumultX 的 `USER-AGENT` 需第三段策略名（构建时注入）；值与 `URL-REGEX` 一样可含逗号，构建时原样保留、不再被逗号截断。
⁹ Egern 的 `and_set` / `or_set` / `not_set` 字段存在，但官方未给出可验证的嵌套写法，暂不产出。

Loon 的 `DOMAIN-WILDCARD` 支持 `*`、`?`、`[...]`（build 1008+），原样透传。

### mihomo rule-provider

`providers/rule-providers.yaml` 在构建时按集合内容生成，可直接粘进配置的 `rule-providers:` 下（放在 `providers/` 而不是 `mihomo/`，避免和规则产物混在一个目录）：

- 全部集合 `behavior: classical` —— `url` 指向的 `mihomo/<集合>.list` 是经典规则文本（每行带 `DOMAIN-SUFFIX,...` / `IP-CIDR,...` 类型前缀）。mihomo 的 `domain` / `ipcidr` behavior 只接受裸域名 / 裸 CIDR：`ipcidr` 用 `ParsePrefix` 解析整行会失败并跳过全部条目，`domain` 会把整行当作字面量域名导致静默永不命中，因此不能按集合内容改标 `domain` / `ipcidr`
- `interval: 43200`（12 小时，与仓库更新节奏一致；客户端可按需调整）

本仓库**不产出 `.mrs` 二进制**：mihomo 首次加载文本规则集后会在 `ruleset cache` 目录自行生成 `.mrs`
缓存，之后启动直接读缓存，服务端预编译只省掉第一次的解析。而 mihomo 的 `convert-ruleset` 不支持
`classical`（源码 `ConvertToMrs` 只接受能转二进制的 strategy），混合集合无法整体转换，产出会变成
「一半集合有二进制、一半只有文本」的不一致状态。

### sing-box（`singbox/`）

产物是 rule-set **二进制**（`.srs`，v2 格式），不是文本——加载时直接 mmap，省掉每次启动的逐行解析。规则类型映射：

| 上游类型 | rule-set 字段 | 说明 |
|---|---|---|
| `DOMAIN` | `domain` | — |
| `DOMAIN-SUFFIX` | `domain_suffix` | 语义与 Surge 一致 |
| `DOMAIN-KEYWORD` | `domain_keyword` | — |
| `DOMAIN-WILDCARD` | `domain_regex` | 通配符转正则 |
| `IP-CIDR` / `IP-CIDR6` | `ip_cidr` | 剥离 `no-resolve` |
| `PROCESS-NAME` / `USER-AGENT` / `URL-REGEX` | — | rule-set 无对应字段，丢弃 |
| `IP-ASN` | — | 仅 route rule 层支持，rule-set 不认，丢弃 |
| `AND` / `OR` / `NOT` | — | 逻辑规则不能进 rule-set，丢弃 |

丢弃条数打在构建日志里。因此 `singbox/` 的数字会比同集合的 `Surge/` 略少（`Direct` 少 36 条进程规则、`AI` 少 3 条 AND 等），属预期。

`.srs` 带不了文本头，所以 `singbox/SOURCES.md` 随产物一起生成，逐集合列出许可与来源——与文本平台的 `# 许可:` / `# 来源:` 头部等价。

## 集合排序依赖（重要）

多个集合之间存在匹配重叠，**配置里规则集的引用顺序决定最终行为**。实测确认的依赖关系：

| 顺序要求 | 原因 |
|---|---|
| **`Direct` 在 `AI` 之前** | 上游 `AI` 也有 `DOMAIN-SUFFIX,z.ai`（走代理），与本仓库 `Direct` 的同一条目冲突；`Direct` 的 `mchost.guru` / `longcat.chat` 后缀还会捕获 `AI` 里的 `trae-api-sg` / `api.longcat.chat` |
| **`Direct` 在 `CDN` 之前** | `Direct-CDN` 本地源（2,213 条实测可直连的 CDN 域名）与 CDN 集合天然重叠；Direct 在前时这部分走直连，其余 CDN 条目继续走 CDN 策略 |
| **`AppleCN` 在 `AppleProxy` 之前** | AppleProxy 有 28 条 iTunes/开发者 CDN 条目会被 AppleCN 覆盖（顺序对则直连，符合设计）；反向地 AppleCN 里 `apps` / `updates.cdn-apple` 等 20 条也会被 AppleProxy 后缀覆盖——顺序错了 Apple 国内服务会绕道代理（认证/激活对出口 IP 敏感，走代理实测 503） |

每次构建会跑 `scripts/conflict.py`，把重叠量化后写进 job summary（只报告、不阻断发布），
调整引用顺序前后可直接对比数字。当前基线（2026-12-27）：精确重复 2,420 组（只统计跨集合重叠；同一集合内 `extended-matching` 变体与普通行同值属集合内部问题，不计入）、
后缀覆盖 2,051 条（只统计多标签后缀；单标签后缀派生覆盖 5,654 条单列，不计入顺序竞争基线）、过宽后缀 109 条。

过宽后缀里最需要注意的是 `GFW` 的 101 条：上游 `global.conf` 含 `DOMAIN-SUFFIX,de`、`,ai`、`,is`
这类单标签 TLD 级条目，一旦引用会吞掉整个 TLD。`Direct` 的 `lan` / `local` / `router` 等则是有意为之
（见下节），不要一并清理。

### `Direct` 集合里的「不可达域名」是设计要求

上游 `direct.conf` 含三类**故意直连**的条目，直连实测不可达属正常，**勿当作死条目清理**：

- **内网 / 保留域名**：`lan`、`*.in-addr.arpa`、`tplinkwifi.net`、`router.asus.com` 等——让路由器管理页与本地服务不走代理
- **PT / 私有种子站**：`m-team.cc`、`chdbits.co` 等——PT 规则明令禁止代理访问，直连防封号
- **校园 IPv6 站**：`bt.neu6.edu.cn` 等——IPv4 探测不可达但 IPv6 正常

## 中国 AI 服务的直连 / 代理分界

中国厂商普遍是「国内站 + 国际站」双轨，不能按厂商名一刀切：

| 厂商 | 国内站（直连，在 `Direct`） | 国际站（走代理，在 `AI`） |
|---|---|---|
| 智谱 | `z.ai`（国际站，实测直连可用） `bigmodel.cn` `chatglm.cn` | — |
| 月之暗面 | `moonshot.cn` `kimi.com` | `kimi.ai` `moonshot.ai` |
| DeepSeek | `deepseek.com` | — |
| MiniMax | `minimaxi.com` `hailuoai.com` | `minimax.io` |
| 阶跃星辰 | `stepfun.com` | `stepfun.ai` |
| 硅基流动 | `siliconflow.cn` | `siliconflow.com` |
| 美团 / 字节 | `longcat.chat` `trae.cn` `mchost.guru` | `trae.ai` |

判定依据：对每个域名分别用国内 DNS（阿里 223.5.5.5）与国外 DNS（Cloudflare 1.1.1.1）解析，用本仓库 `ChinaIP` 网段判定归属，**并在中国大陆宽带下直连实测可达性与延迟**。`z.ai` 虽无国内 GeoDNS 节点（国内外都解析到阿里云国际 8.216.131.x），但移动宽带实测直连 0.33~0.62s 稳定（CMI 对阿里国际链路有优化），与代理持平，故走直连；`kimi.ai` / `moonshot.ai` / `minimax.io` 等国际站直连 0.5~3.5s 且抖动大，走代理。

阿里 / 百度 / 腾讯 / 字节主站（`aliyuncs.com` `baidu.com` `tencent.com` `bytedance.com` 等）已被 `CN` 集合覆盖，未在 `Direct` 重复登记。

## 许可与上游署名

本仓库的聚合产物与构建脚本以 **AGPL-3.0** 发布（见 [LICENSE](LICENSE)）——采用所用上游中最严格的许可，避免跨许可组合产生歧义。**这不是法律意见**，商用或再分发前请自行核对各上游条款。

规则内容来自下列上游，**各上游著作权归其作者**：

| 上游 | 许可 | 用于 |
|---|---|---|
| [SukkaW/Surge](https://github.com/SukkaW/Surge)（ruleset.skk.moe） | AGPL-3.0 (SukkaW/Surge；ip/china_ip.conf 为 CC BY-SA 2.0) | CN / CDN / ChinaIP / TG / GFW / Speedtest / AI / AppleCN / Direct |
| [Loyalsoldier/surge-rules](https://github.com/Loyalsoldier/surge-rules) | GPL-3.0 | ChinaIP / GFW |
| [ACL4SSR/ACL4SSR](https://github.com/ACL4SSR/ACL4SSR) | CC BY-SA 4.0 | GFW |
| [Elysian-Realme/FuGfConfig](https://github.com/Elysian-Realme/FuGfConfig) | MIT | AppleCN / AppleProxy |
| [fmz200/wool_scripts](https://github.com/fmz200/wool_scripts) | GPL-3.0 | AI |
| [EAlyce/conf](https://github.com/EAlyce/conf) | MIT | AI |
| [kelee.one/Tool](https://git.repcz.link/kelee.one/Tool) | 未声明 | AI / Speedtest |

> kelee 的 SpeedtestInternational.lsr / AI.lsr 是 AI 与 Speedtest 集合的主体内容且**未声明许可**：
> 产物会如实标注「未声明」，再分发前请自行确认上游条款。
>
> 这是本仓库目前唯一的**单点依赖**：`SpeedtestInternational.lsr` 的 18,500 条占 `Speedtest` 集合 96%，
> 其 AI.lsr 另有 38 条 Sukka 未收录的条目，而 GitHub 上没有等价镜像（Repcz/Tool 无 Speedtest 文件、
> luestr/ProxyResource 无该文件）。上游停止服务时这两个集合会大幅缩水，回归闸门会拦下发布。

每个产物头部都写有 `# 许可:` 与 `# 来源:`，订阅文件离开本仓库后仍可溯源。新增或更换上游时只改 `sources/sources.yaml`（源表与许可的唯一来源）；本表由 Lint（`scripts/lint_artifacts.py`）逐项核对与 `sources/sources.yaml` 一致，不一致直接构建失败。

## 构建流水线

`Merge.yml` 共 10 个步骤，只做编排（检出、下载、装 sing-box、构建、Lint、重叠分析、推送、摘要、清理运行记录）；构建逻辑全部在 `scripts/` 里，可单元测试：

| 脚本 | 职责 |
|---|---|
| `scripts/fetch_sources.py` | 读 `sources/sources.yaml`：curl 加固下载 / 并发 8 / 截断护栏 / 快照降级 / manifest |
| `scripts/install_singbox.sh` | 固定版本 + 4 平台 sha256 安装/复用 sing-box |
| `scripts/build_platforms.py` | 归一化 + 五个文本平台转换 + providers 模板 + sing-box JSON/`.srs`/`SOURCES.md`（复用 `scripts/rulecommon.py` 与 `scripts/gen_singbox.py`） |
| `scripts/lint_artifacts.py` | 推送前 Lint 闸门（结构/计数/重复/provider/许可/回归/README 许可表） |
| `scripts/job_summary.sh` | Job summary 渲染 |
| `scripts/conflict.py` | 跨集合重叠报告 |

`tests/` 用 `unittest` 覆盖 glob→regex、归一化/去重、各平台转换（含含逗号的 `USER-AGENT` / `URL-REGEX`）、`sources.yaml` 校验、README 许可表核对、fetch 缓存/截断/重试逻辑。以下几项机制值得了解：

### 上游降级（`.github/upstream-cache/`，实现：`scripts/fetch_sources.py`）

每个上游 URL 在 `.github/upstream-cache/` 有一份「最近一次确认可用」的快照，由 `manifest.tsv` 记录状态（第三列时间戳语义是**最近一次内容变化时间**，即抓取成功且内容有更新；内容未变时保留旧值，不代表最近一次抓取成功的时间）：

- 抓取成功且内容变化 → 覆盖快照，更新时间戳
- 抓取成功但内容未变 → 保留旧快照与旧时间戳，避免产生「只改时间」的空提交
- 抓取失败 / 返回 HTML 挑战页或 JSON 错误体 / 非空行不足 3 行 → 沿用快照继续构建，源在 manifest 中标记降级，并在 job summary 与提交消息里留痕（提交消息逐条列出降级源与原因，最多 5 条）
- 抓取返回 HTTP 200 但不像规则集 / 疑似截断 → 对同一 URL 带 `Cache-Control: no-cache` 重试 1 次，仍失败才降级
- 响应疑似截断（非空行数 < 旧快照的 90%，阈值 `SNAPSHOT_MIN_RATIO` 可调）→ 视为可疑响应，沿用旧快照并在 manifest 标 `响应疑似截断`，**不覆盖快照**
- 抓取失败且**没有**快照（新增源从未成功过）→ 直接失败，不猜内容
- curl 带硬上限：仅 https（重定向也是）、最多 3 次重定向、单响应 ≤ 5 MiB、单次 `max-time 30s`；所有上游源摊平为唯一 URL 限流并发（并发 8），集合内不再串行；同一 URL 重复登记会在下载前被断言拦下

### 回归闸门

Lint 会把本次产物与 `HEAD`（上一版）逐文件比对条目数：

- 单文件跌幅 > 10% → 失败（疑似上游异常）
- 单文件跌幅 > 5% → 警告
- 平台合计跌幅 > 5% → 失败
- **扣除上一版的重复条目**后再比，避免「修复去重」被自身误判为上游异常

### 产物 Lint

由 `scripts/lint_artifacts.py` 执行，推送前校验：字段结构与平台越权选项、域名/WILDCARD 字符集、头部计数与实际条目数一致、Egern YAML 可解析、各平台产物重复条目/重复规则值 = 0、`providers/rule-providers.yaml` 的 behavior/url 与对应文件格式匹配、每个集合在每个平台都有产出、**`# 许可:` / `# 来源:` 缺失即失败**、README 许可表与 `sources/sources.yaml` 一致。

### 只读 CI（`.github/workflows/ci.yml`）

PR 与 push 到 `main` 时触发，`permissions: contents: read`，`concurrency` 独立于写队列
（`repo-write` 只归 Merge / ClearCommits）。依次跑：`actionlint`（含 run 块 shellcheck）、
`bash -n scripts/*.sh`、`shellcheck scripts/*.sh`、`python3 -m py_compile scripts/*.py`、
`python3 -m unittest discover -s tests -v`，
然后 `scripts/verify.sh --offline -q`——用已提交的 `upstream-cache` 快照做离线重建，
要求产物与 `HEAD` 逐字节一致。Dependabot 的 actions 升级 PR 也会经过这套闸门。

### 历史清理

`ClearCommits.yml`（仅手动触发，`workflow_dispatch`）把历史重建为单提交，同时删除旧的运行记录。

- **安全守卫**：强推前 `git fetch origin main` 并校验远端 main 仍等于本次检出的提交，不一致直接拒绝；push 使用 `--force-with-lease=refs/heads/main:<核验过的远端 SHA>`，若 fetch 之后远端又被更新（人类提交或未走队列的 push）会被拒绝而不是静默覆盖。
- **并发/排队语义**：与 `Merge` 共用 `concurrency: repo-write`（`cancel-in-progress: false`）能防止两者同时运行，但 GitHub 的排队语义是「同 group 中新排队的 pending run 会取代先前仍 pending 的 run」。执行前请避开 Merge 的定时点（UTC 00:05 / 12:05），不要同时手动触发两个 workflow；若 ClearCommits 被挤掉或拒绝，确认远端状态后重新触发即可。
- **强推的不可逆影响**：重建后旧 commit SHA 全部失效（外部引用旧 SHA 的 PR/issue 链接、fork 同步会失效），jsDelivr `@main` 分支缓存也会整体失效并回源一次。确认可以接受再执行。

## 本地验证

改完 workflow 或规则源，推送前跑一次：

```
scripts/verify.sh
```

它做三件事：静态检查（`actionlint` 含 run 块 shellcheck、`bash -n`、`shellcheck scripts/*.sh`、`python3 -m py_compile scripts/*.py`、`python3 -m unittest discover -s tests`）→ 用 PyYAML 解析 `Merge.yml` 并在临时副本里按顺序跑一遍各 run 步骤 → 报告「推送后 CI 会提交哪些文件」。**不碰当前工作区**：构建与 `RUNNER_TEMP` 都隔离在临时目录（不再共用 `/tmp/dl`，可并发运行），失败也不会留下半成品。

```
scripts/verify.sh -q               # 只看结论
scripts/verify.sh -k               # 保留临时目录，排查用
scripts/verify.sh --offline        # 离线重建：上游源用 upstream-cache 快照「应答」，产物须与 HEAD 字节级一致
VERIFY_SINGBOX_TARBALL=<官方 tarball> scripts/verify.sh --offline -q   # 连 sing-box 下载也不出网（CI 用法）
```

依赖：`bash` 4.3+（下载步骤使用 `wait -n`）、`actionlint`、`shellcheck`、`curl`、`python3`（Lint 需要 PyYAML：CI 用系统包 `python3-yaml`，本地缺失时脚本自建 venv）。

## 本地规则源

上游没有、但需要长期存在的条目，写成 `sources/<名称>.list`，然后在 `sources/sources.yaml` 对应集合的源列表里加一条 `local:` 条目（`upstream: local`）：

```yaml
sets:
  Speedtest:
    - url: https://ruleset.skk.moe/List/domainset/speedtest.conf
      upstream: sukka
    - url: https://git.repcz.link/kelee.one/Tool/Loon/Lsr/SpeedtestInternational.lsr
      upstream: kelee
    - local: sources/Speedtest.list
      upstream: local
```

`local:` 路径相对仓库根。它和上游源走**同一条**流水线：一样参与标准化、去重、排序，重复条目不会产生冗余；区别只是不下载、不进 `upstream-cache` 快照——内容本来就跟 git 一起版本化。文件不存在或为空会直接构建失败，不会静默略过。

目前的本地源：

| 文件 | 条目 | 内容 |
|---|---:|---|
| `sources/Speedtest.list` | 2 | `DOMAIN,speed.skk.moe`（skk 自建测速页）+ `DOMAIN-SUFFIX,radar.cloudflare.com`（Cloudflare Radar 测速）——上游均未收录 |
| `sources/AppleCN.list` | 5 | Apple ID 认证域名（`appleid` / `gsa` / `idmsa` / `account` / `albert`）。上游已有 `DOMAIN-SUFFIX,apple.com` 覆盖，此处作兜底与显式化 |
| `sources/Direct.list` | 21 | 中国 AI 服务商国内站（全为 `DOMAIN-SUFFIX`），判定依据见上节 |
| `sources/Direct-CDN.list` | 2,213 | CDN 集合中「直连安全」子集。2026-11-14 双轮实测建立（1,751 条），2026-11-21 复核：移除 9 条已转为污染/被墙的条目、新增 448 条新晋双轮确认域名。另有 87 条变慢但可达（1.5~3.5s）与 363 条抖动，均保留。2026-12-10 剔除 7 条共享托管域（`pages.dev` `netlify.app` `web.app` `firebaseapp.com` `now.sh` `onrender.com` `codeberg.page`）：这类后缀任何人可部署内容，单人实测不能外推，且与 CDN/GFW 集合主张冲突 |

> `Direct-CDN.list` 是网络实测快照，会随时间与网络环境过期。建议每隔一两个月用同样方法（国内 DNS 与国外 DNS 对比 + 大陆宽带直连实测）复核。

## 已停止产出

- **Shadowrocket**（2026-10-28 起）：该客户端无公开的官方规则语法文档，无法验证适配是否正确，不再维护。
- **Stash**（2026-10-28 起）：不再产出。

## 维护

改构建逻辑改 `scripts/` 下对应脚本与 `sources/sources.yaml`；改步骤编排改 `.github/workflows/Merge.yml`。bash 基线为 4.3+：CI 用 ubuntu-24.04 自带的 bash 5.x，本地复跑用 `brew install bash` 后的 `/opt/homebrew/bin/bash`（macOS 自带仍是 3.2）。

产物头部（规则名称 / 统计 / 许可 / 来源）由 `scripts/rulecommon.py` 的 `render_header()` 统一生成（与旧 `rulehdr.sh` 输出逐字节一致），Surge / Loon / QuantumultX / mihomo / Egern 五个文本平台共用同一份实现——改头部格式只改这一个文件。sing-box 产二进制，带不了文本头，许可与来源改由 `singbox/SOURCES.md` 承载。新增上游源时改 `sources/sources.yaml` 并同步本仓库 README 的许可表（Lint 会核对两者一致）。

`actions/checkout` / `Mattraks/delete-workflow-runs` 等 Action 由 Dependabot 每日检查更新（`.github/dependabot.yml`），均以 commit SHA 固定。

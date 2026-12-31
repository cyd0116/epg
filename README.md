# 央卫 EPG 自动工作流

从 **7 天完全版 XMLTV**（默认 `kuke31/xmlgz/main/all.xml.gz`）自动裁剪出
**央卫频道 + 北京纪实科教 + 金鹰纪实 + 凤凰中文 + 凤凰资讯 + 凤凰香港** 的节目单，
由 GitHub Actions **每天轮询 4 次**（2 档对齐主源 + 2 档巡检），产出可直接订阅的 `.xml` / `.xml.gz` 直链。

- 零第三方依赖，只用 Python 标准库（`setup-python` 之外不需要 `pip install`）
- 单一数据源：按配置顺序取**第一个成功**的源，绝不合并多个源（避免混写）
- **时间完全跟随数据源**：源给几天的节目就全取几天，不按固定 7 天硬裁
- **所有纳入频道都有别名兼容表**（`config/aliases.json`），含 4K/8K 超高清专名，可编辑
- 上游不变则输出逐字节一致，不产生空提交；任何源都失败时保留上次有效输出

---

## 一、三步开始用

### 1. 新建仓库并上传（**注意 `.github` 是隐藏目录**）

```bash
git clone https://github.com/<你的用户名>/<新仓库名>.git
cd <新仓库名>
unzip EPG央卫七天_自动工作流_成品.zip     # 解压到仓库根目录
git add -A && git commit -m "init epg7d" && git push
```

解压后仓库根目录应能看到：

```
.github/workflows/update-epg.yml
scripts/build_epg.py
config/sources.json
config/filters.json
config/aliases.json
output/.gitkeep
tests/test_build_epg.py
README.md
```

> ⚠️ 用 GitHub 网页「Add file → Upload files」拖拽上传，**隐藏目录 `.github` 很可能被忽略**。
> 上传后请确认 `.github/workflows/update-epg.yml` 存在；若没有，用网页
> 「Create new file」输入路径 `.github/workflows/update-epg.yml`，把压缩包里同名文件内容粘进去。
> 没有这个文件，Actions 不会运行。

### 2. 检查一次权限

仓库 **Settings → Actions → General → Workflow permissions** 选 **Read and write permissions**
（工作流里已声明 `permissions: contents: write`，但仓库侧若把 GITHUB_TOKEN 限制为只读会写不回去）。

### 3. 手动触发第一次

仓库 **Actions → 更新央卫七天EPG → Run workflow**。
日志末尾出现 `完成：channel=… programme=… coverage_days=…` 即成功，`output/` 下生成 3 个文件。

---

## 二、拿到的直链

```
https://raw.githubusercontent.com/<用户名>/<仓库名>/<分支>/output/epg_cc7d.xml.gz
https://raw.githubusercontent.com/<用户名>/<仓库名>/<分支>/output/epg_cc7d.xml
https://raw.githubusercontent.com/<用户名>/<仓库名>/<分支>/output/manifest.json
```

国内拉不动 raw 时可套 CDN 前缀：

```
https://cdn.jsdelivr.net/gh/<用户名>/<仓库名>@<分支>/output/epg_cc7d.xml.gz
```

`manifest.json` 是本次生成报告：源名、**实际覆盖天数** `coverage_days`、
覆盖首尾时间、频道清单（含每个频道归到的 canonical 名）、频道数/节目数、两份文件的 sha256。

**配到 OK 影视 / 酷9 时**：`lives[].epg` 或 EPG 地址**只写上面一条 URL**，不要写逗号多源串。

---

## 三、数据源是几天，就取几天（完全取）

`kuke31/xmlgz` 的 README 原文：**「当天预告，七天回看（含当天），每天 00:30 10:05 各更新一次」**，
`all.xml.gz` 即「回看七天压缩包（含当天）文件」。[citation:4][citation:6]

**本工作流不假设固定 7 天**：`config/filters.json` 的 `window_days: 0` 表示
**不做任何时间裁剪** —— 纳入频道的 `<programme>` 一条不删，源里给几天就完整输出几天。
所以上游若改成 8 天、或某频道只有 3 天，输出都如实跟随，`manifest.json` 的
`coverage_days` 会报告实际跨度。

> 需要固定窗口时，把 `window_days` 改成 `N`（如 7），即按北京时间今天 00:00 起 N 天裁剪，
> 与窗口交叠的节目（含跨零点正在播的）会保留。

`+0800`、`+0000` 偏移与无偏移（按北京时间解释）都支持解析，用于计算覆盖跨度。

---

## 四、跟随上游更新的节奏（不再每小时轮询）

`cron` 用 **UTC**，北京时间 = UTC+8。当前配置 **4 次/天**：2 档严格对齐主源实证更新 + 2 档巡检。

| 北京时间 | UTC cron | 作用 |
|---|---|---|
| 00:45 | `45 16 * * *` | 主源 **00:30** 更新后 |
| 10:20 | `20 2 * * *` | 主源 **10:05** 更新后 |
| 16:20 | `20 8 * * *` | 巡检：备用源更新 / 主源故障恢复 |
| 22:20 | `20 14 * * *` | 巡检：同上 |

依据：kuke31 README 明确「00:30 / 10:05 各更新一次」；仓库提交 `00:23` / `10:02`
与真实 `all.xml.gz` 文件头「文件生成时间: 2026-12-30T10:01:18+08:00」吻合。[citation:4][citation:6]
**另两源的更新节奏无公开实证**（我这侧沙盒直连被 403 拦下），故不臆造对齐档，
而是加 2 档巡检把任意源的更新/故障恢复滞后压到约半天，**不回到每小时轮询**。
想加密就改 `.github/workflows/update-epg.yml` 的 cron（如每 4 小时），push 即生效。

改 `.github/workflows/update-epg.yml` 里的 cron 后 push 即生效。
GitHub Actions 的 scheduled 任务可能有几分钟排队延迟；`git diff --cached --quiet`
保证上游没变时不会刷出无意义提交。另支持 **Run workflow 手动触发** 和
**改 config/scripts/yml 后 push 立即重跑**。

---

## 五、可编辑配置

改完 `config/` 里任一文件并 push，会立刻触发一次重跑，不用等定时。

### `config/sources.json` —— 数据源

| 字段 | 说明 |
|---|---|
| `enabled` | `true` 才会参与；**按数组顺序取第一个成功的源** |
| `url` | 地址，支持 `https://`、`file://`、本地路径；`.gz` 按魔数自动解压，明文 `.xml` 也可以 |
| `name` | 源名，写进 `generator-info-name` 与 manifest |
| `timeout_seconds` | 单源下载超时，默认 90 |
| `merge_sources` | 固定 `false`，即「首个成功源」，不支持合并 |

当前交付 **3 个源，全部 `enabled`，数组顺序即优先级**：

| 顺序 | 源 | 说明 |
|---|---|---|
| 1 | `https://raw.githubusercontent.com/kuke31/xmlgz/main/all.xml.gz` | 主源，作者公开源，7 天含当天，实证 00:30 / 10:05 两更 |
| 2 | `https://epg.zsdc.eu.org/t.xml.gz` | 第一备用 |
| 3 | `https://baoer.org.cn/x.xml.gz` | 第二备用 |

> **顺序故障转移，绝不合并**：第 1 个成功就停，后面两个完全不下载；只有前一个失败才试下一个。
> 想改优先级就调数组顺序；想临时停用某源把它 `enabled` 改 `false`；想加源就复制一段。
> 每个源可选写 `min_channels` / `min_programmes` 覆盖全局校验阈值（备用源规模不同时不被误判为异常）。

### `config/filters.json` —— 频道范围与时间

- `window_days: 0` —— 完全跟随数据源（见第三节）；`>0` 为固定窗口
- `timezone_offset_hours: 8` —— 北京时间
- `channel_include_patterns` —— 范围正则：`CCTV` / `央视` / `中央…台` / `中央…套` / `卫视`
- `channel_include_names` —— 点名的 5 个频道
- `channel_exclude_patterns` / `channel_exclude_names` —— **翡翠台已按要求删除并显式排除**
- `validation.min_channels` / `min_programmes`（默认 20 / 500）—— 低于阈值判定该源异常，自动换下一个源

### `config/aliases.json` —— 别名兼容（重点）

**所有纳入范围的频道都配有别名组**：CCTV-1~17（含 5+）、各省级卫视（含东方/卡酷/三沙等）、
5 个点名频道，共 **57 组 / 416 条别名**。例如：

| canonical | 部分别名 |
|---|---|
| `CCTV-9` | `CCTV-9 纪录`、`CCTV9 纪录`、`央视九套`、`中央九台`、`CCTV-9 Documentary`、`CCTV9 高清` |
| `北京纪实科教` | `BRTV纪实科教`、`纪实科教频道`、`北京纪实`、`冬奥纪实`、`BTV科教`、`BRTV纪实科教8K` |
| `金鹰纪实` | `湖南金鹰纪实`、`金鹰纪实频道`、`Golden Eagle Documentary` |
| `凤凰中文` | `凤凰卫视中文台`、`凤凰卫视(中文台)`、`Phoenix Chinese Channel`、`凤凰中文台` |
| `凤凰资讯` | `凤凰卫视资讯台`、`Phoenix InfoNews`、`凤凰新闻台` |
| `凤凰香港` | `凤凰卫视香港台`、`Phoenix Hong Kong Channel`、`鳯凰衞視(香港台)` |
| `CCTV-16 4K` | `CCTV16 4K`、`CCTV-16 4K 超高清`、`CCTV16奥林匹克4K`、`中央广播电视总台奥林匹克4K` |
| `CCTV-4K 超高清` | `CCTV4K`、`CCTV-4K 超高清`、`中央广播电视总台4K超高清`、`央视4K` |
| `CCTV-8K 超高清` | `CCTV8K`、`CCTV-8K 超高清`、`央视8K超高清` |

匹配文本 = `<channel id>` + 全部 `<display-name>`；归一规则（小写、去标点空白、
去 `高清/标清/4K/8K/HD/SD/频道/channel` 修饰词，**保留 `+` 以区分 CCTV-5 / CCTV-5+**）
后做子串包含匹配，**按别名长度降序判定**，避免 `cctv1` 误命中 `cctv10`、
`科教` 误命中 `北京纪实科教` 这类冲突。

`priority_patterns` 是**专名优先层**：在原始文本（未归一）上按数组顺序判定，
保留 `4k`/`8k`/`超高清` 修饰词 —— 因为 `normalize()` 恰恰会去掉画质词，
若让这些别名进归一子串层就会退化成 `cctv`/`央视` 裸词、误命中全系列。
所以这 3 组由优先层判定，不参与归一匹配（系统性隔离）。

可自由增删别名；新增频道请同时建组。`manifest.json` 的 `channels[].canonical`
与 `canonical_counts` 可直接核对每个频道归到了哪一组。

---

## 六、输入链健壮性（参考 taksssss/tv 后补齐）

完整链路：`下载重试 → gzip 自动识别 → 控制字符清洗 → HTML 页/根节点校验 →
XML 解析 → 频道裁剪 → 完全取时间 → 幂等输出 → 失败保留旧文件`。

| 环节 | 行为 |
|---|---|
| 下载 | `retry_count`（默认 3）次重试 + 1 秒退避，应对短时抖动/5xx；本地文件不重试 |
| 解压 | 按 gzip 魔数自动识别，明文 `.xml` 也可以 |
| **控制字符清洗** | 把 XML 1.0 禁止的控制字符（0x00-08 / 0x0B / 0x0C / 0x0E-0x1F）替换为空格，**不删节目、不裁时间**；仅对 UTF-8/ASCII 兼容编码做纯字节替换，UTF-16/32 原样放过由 ElementTree 解码，零编码转换副作用。清洗数写入 `manifest.json` 的 `sanitized_control_chars` |
| 明确拒绝 | HTML 错误页（403/防盗链/维护页）直接报「服务器返回 HTML 页面」；根节点非 `tv` 直接报「根节点应为 tv」，不再伪装成「频道数不足」 |
| 校验 | 频道/节目数低于阈值判定源异常，自动换下一个源；全部失败保留上次有效输出 |
| 陈旧告警 | 覆盖截止时间距今 ≥3 天时打 `WARN` 日志（参考 tak 的 3 天检查），**不改退出码、不覆盖 output、不需要任何 secrets** |

这份真实上游数据（18.8 MB XML）控制字符计数为 0，清洗前后输出 sha256 完全一致，
即"干净数据零行为变化"；脏数据则由原来的「整体判源失败、静默错过当天更新」变为可用。

---

## 七、本地自检

```bash
python3 -m unittest discover -s tests -v
```

**27 项自检**覆盖：频道范围、完全取模式不裁时间、跨年窗口与跨零点、`+0000` 偏移、
多源故障转移、不混写、校验失败保留旧输出、幂等字节一致、明文 xml 源、
workflow YAML、交付配置、100 频道 / 14000 节目真实规模压测、
**全 416 条别名逐条命中正确 canonical**、别名形态上游与翡翠台剔除、
可选固定窗口模式、cron 精确 4 档、裸主题词不误命中地方频道、控制字符清洗、HTML 页/非 tv 根明确拒绝、下载重试、UTF-16 零副作用放过、3 源顺序与 failover 到第三源、按源覆盖校验阈值、4K/8K 专名纳入且不误伤 CCTV-1~17。

```bash
python3 scripts/build_epg.py \
  --config config/sources.json --filters config/filters.json \
  --aliases config/aliases.json --out-dir output --now 2026-12-30
```

`--now` 只用于测试固定「今天」；正常跑（Actions）不传。

---

## 八、出问题怎么看

| 现象 | 处理 |
|---|---|
| Actions 里没有这个工作流 | 检查 `.github/workflows/update-epg.yml` 是否真的在仓库里；网页上传最容易漏隐藏目录 |
| `git push` 报权限错 | Settings → Actions → General → Workflow permissions 勾 Read and write |
| 日志 `全部 N 个源均失败` | 逐个看「源失败」原因；常见是上游临时 403/超时，或频道/节目数低于阈值；`output/` 保持上次有效文件不变 |
| 频道多了/少了 | 调 `filters.json` 的规则或 `aliases.json` 的别名组，用 `manifest.json` 的 `channels` 与 `canonical_counts` 核对 |
| 想立刻重跑 | Actions 页 Run workflow，或改一下 `config/` push |

---

## 九、设计约束与如实边界

- **不合并多源**：oku 侧经验是「两源并发同 key、先到先得」会混写，所以做成顺序故障转移 + 单源产出。
- **失败不覆盖**：全部源失败时脚本非零退出且不写 `output/`，Actions 也不会产生提交。
- **完全取**：不假设上游天数，也不造出上游没有的节目；输出天数由源唯一决定。
- **可复现**：gzip 固定 `mtime=0`、XML 固定缩进、manifest 不含生成时间，上游不变则三个文件逐字节不变。
- **未做真机上游直连测试**：交付前沙盒直连 `raw.githubusercontent.com` 超时（网络策略），
  故用等价合成 XMLTV（`.gz`、明文、跨年、`+0000` 偏移、100 频道 / 14000 节目）
  做全链路与真实规模压测，并在临时 git 仓库模拟 Actions 的
  「首次提交 → 上游不变跳过 → 上游变化立即提交」三步。
  GitHub Actions runner 访问同平台 raw 属常规路径，首次手动触发一次看日志即可确认。
- 别名表覆盖常见写法，但**不能保证穷尽上游所有命名变体**；上游若出现新写法，
  看 `manifest.json` 里 `canonical` 与原始 `name` 的差异，往 `aliases.json` 补一条即可。
- 上游若停止更新或改了更新时刻，调 `sources.json` 候选源或 workflow 的 cron。


---

## 十、真实上游实测（2026-12-30）

交付前通过 jsDelivr CDN 取到**真实** `kuke31/xmlgz/main/all.xml.gz` 并完整跑通构建链：

| 项 | 实测值 |
|---|---|
| 上游 `all.xml.gz` | 1,361,183 B（1.30 MB），解压 18,796,007 B（17.9 MB） |
| 文件头生成时间 | `2026-12-30T10:01:18+08:00`（与 10:05 档吻合） |
| 命中频道 | **76** 个 |
| 节目数 | **22,409** 条 |
| 实际覆盖 | **7 天**，`20261224000000 +0800` ~ `20261230235959 +0800` |
| 成品 `epg_cc7d.xml` | 3,307,463 B（3.15 MB） |
| **成品 `epg_cc7d.xml.gz`** | **229,010 B ≈ 223.6 KB ≈ 0.22 MB** |
| `manifest.json` | 9,784 B（本版含 4K/8K canonical 分组） |
| 构建耗时 | 约 1.5 秒 |

即：**订阅下载的是约 224 KB 的 gz 文件**（`epg_cc7d.xml.gz`，229,010 B），
只有上游全量包的约 1/6；同目录明文 `epg_cc7d.xml` 约 3.15 MB。

本版把 `19 CCTV4K` / `20 CCTV8K` 从"范围兜底"精确归到
`CCTV-4K 超高清` / `CCTV-8K 超高清` 组；主源里 `17 CCTV16` 归 `CCTV-16` 组
（该源没有独立的 `CCTV-16 4K` 频道名，但优先正则已支持，其它源出现即精确纳入）。
**频道数、节目数、gz 字节与 sha256 与上一版完全一致**（`e78678c1640f9e19`），只是归类更准。
实际大小会随上游每天节目条数与频道数小幅浮动，以仓库 `output/` 里当次文件为准。

这次真实实测还查出并修掉一个别名误命中：裸主题词 `科教` / `社会与法` 会把
`129 广东经济科教`、`102 重庆社会与法` 等 10 个地方频道误归到 CCTV-10 / CCTV-12。
剔除 7 条裸主题词别名后，CCTV-10 组只剩 `11 CCTV10`、CCTV-12 组只剩 `13 CCTV12`，
并加了回归测试 `test_18` 防止回潮。


---

## 十一、与 taksssss/tv 工作流的对照与取舍

认真读过 `taksssss/tv` 的 `.github/workflows/epg.yml`（含 `files.json`、`sync2gitee.yml`、
`monthly-cleanup-gitee.yml`）。它是**多源镜像**：`files.json` 里 8 个源各自产出独立文件，
每 2 小时检测一次，下载用 `curl --retry 5 --retry-all-errors`，`file --mime-type` 识别 gzip，
清洗控制字符，`xmllint` 校验根节点与数据节点，`cmp` 判变化才覆盖，
记录 `last_update.json` + 3 天过期检查 + 企业微信告警，最后 `repository_dispatch`
触发同步到 Gitee 并每月用 orphan 分支清理历史。

**吸收的（都是零副作用、不改核心语义）**：下载重试、控制字符清洗、
HTML 错误页/根 `tv`/数据节点的明确校验、3 天陈旧告警（改为纯日志）、
内容变化才提交、失败保留旧文件、gzip 自动识别。

**没有照搬的，以及原因**：

| tak 机制 | 我们的取舍 |
|---|---|
| 每 2 小时轮询 | 不照搬。它镜像 8 个节奏不同的源必须高频；我们是 3 源**顺序 failover**，主源实证 2 更/天 → 2 档对齐 + 2 档巡检 = 4 次/天，不回到每小时 |
| `files.json` 多源并列产出 | 不采用。我们的 `sources.json` 是**顺序故障转移**（首个成功即停、绝不合并），仍是"只使用单一数据源"，避免 oku 侧实证过的多源混写 |
| `DOWNLOAD_PROXY` secret + `proxy:` 前缀 | 不采用。Actions runner 访问同平台 `raw.githubusercontent.com` 属常规路径；引入可选代理反而增加"配错即失败"的面。国内取用直链可套 README 第二节的 jsDelivr 前缀 |
| 企业微信告警 / 一堆 secrets | 不采用。改为日志 `WARN`，零配置、零外部依赖 |
| 同步到 Gitee + 月度 orphan 清理 | 不采用。成品是传 GitHub 即可用，README 已给 jsDelivr CDN 直链方案；force push/orphan 重置对使用中的仓库有协作风险 |
| 针对 `epg.pw` 硬编码 `+0000→+0800` | 不采用。不做源特判，保持通用；`kuke31` 本来就是 `+0800` |

**一个如实提示（长期维护，未擅自改动）**：当前每次提交会把约 3.15 MB 明文 xml +
224 KB gz 一起写进 git 历史，一天最多 2 次。tak 用月度 orphan 重置解决 Gitee 配额，
但那需要 force push，我们没有替你做。若仓库跑了一两年后体积明显变大，
可选做法是给 workflow 加一个月度 orphan 压缩，或只提交 `.gz` + `manifest.json`
（会失去明文 xml 直链）。按稳妥原则，这属于"到时再决定"的维护项，本版不动。

**边界**：本版没有做真机 GitHub Actions runner 的端到端实跑（沙盒无 runner），
但用临时 git 仓库模拟了"首次提交 → 上游不变跳过 → 上游变化立即提交"三步，
并用**真实** `kuke31` 上游数据完整跑通构建链；首次上传后手动 Run workflow 一次看日志即可确认。


---

## 十二、本版（3 源 + 4K/8K 专名）如实边界

- `https://epg.zsdc.eu.org/t.xml.gz` 与 `https://baoer.org.cn/x.xml.gz` 在我这侧
  沙盒/资源解析服务均取不到（403 `policy_default_denied`），**未做真机内容验证**：
  它们的频道命名、节目条数、时间跨度、更新节奏都未实证。
  因此用了两处稳妥设计：按源可覆盖校验阈值（避免规模不同的备用源被误判异常）、
  2 档巡检（避免臆造对齐时刻）。首次上传后建议手动 Run workflow 一次看日志：
  若主源失败，日志会依次出现「尝试源 → 源失败 → 采用源」，可直接确认 failover 是否生效。
- 主源 `kuke31` 里没有独立名为 `CCTV-16 4K` 的频道，只有 `CCTV16`（已纳入，归 `CCTV-16` 组）；
  `CCTV-16 4K` 组的优先正则已就绪，备用源若出现该写法会被精确纳入、不会误伤 CCTV-1~17。
- 4 次/天是"合理增加"而非"尽量多"：2 档有 A 级更新时刻证据，2 档是无证据源的兜底巡检；
  想在真机上加密，直接改 yml 的 cron 即可，其余机制不用动。

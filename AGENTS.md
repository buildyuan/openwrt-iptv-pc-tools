# AGENTS.md — 给 AI 助手的执行卡

> 目标：让另一个 AI 在**只读本仓库**的情况下，明白每个脚本的职责、输入输出、副作用与禁区，
> 能安全地帮用户跑通「抓包 → 解析 → 重放 → 比对」，并在扩展时保持仓库约定。

## 0. 安全红线（必须遵守）

1. **不打印、不提交任何真实凭据**：`config/capture.env`、`config/stb-auth-params.json`、`capture/` 下所有产物（pcap、http dump、channels.json、official-epg.json、报告）都是本机私有数据，已在 `.gitignore` 中。回答用户时不要把其中的 Token / MAC / STBID / UserID / 节点 IP 原样复述到公开场合。
2. **不在代码和文档里写死运营商侧具体值**：MAC、STBID、UserID、节点 IP、`categoryId`、stbType、频道名、省市名、组播网段、公共 EPG 域名——一律走配置/参数文件或占位符。
3. **不破坏路由器现状**：抓包模式只允许用 `capture-ctl.py` 的 `start` / `pull` / `restore`；它用 `ip link` 临时改网桥、不改 uci；任何其它 `uci`/`ip` 改动都不属于本仓库职责（属于 `openwrt-iptv-playbook`）。
4. **一次只改一个变量**；改路由器前提醒用户「抓包期间电视直播会中断」；`restore` 后必须确认 `CHECK itv-ip: OK` 与 `CHECK igmpproxy: OK`。
5. **不尝试破解认证**：`Authenticator` / `tempKey` 只能来自抓包重放；不写猜测密钥、不爆破、不伪造令牌。
6. **不公开再分发业务数据**：频道表、节目单、抓包原文属于运营商业务数据，只在本地用于分析。

## 1. 仓库约定

- **命名**：文件/目录全小写、kebab-case（`capture-ctl.py`、`parse-channel-list.py`、`router-ssh.py`）；Python 模块因通过 `importlib` 按路径加载，文件名同样用 kebab-case，不依赖 `import` 语句。
- **语言**：文档中文；脚本注释/docstring 中文；输出日志为英文关键字（便于 grep：`CHECK ...: OK/FAIL`、`FAIL_AUTH`、`DONE`）。
- **换行**：LF（`.gitattributes` 已强制）。
- **运行时目录**：`capture/`（pcap → http → channels → epg → report），不入库；配置在 `config/`，其中 `.example` 入库、真实文件不入库。
- **目录按域划分**：`scripts/iptv/` 只放 IPTV 频道表脚本，`scripts/epg/` 只放 EPG 节目单脚本，`scripts/capture/` 放两者共用的抓包/解析工具（`capture-ctl.py`、`parse-http.py`），`scripts/lib/` 放被导入的共享库；不得把 IPTV 与 EPG 的业务脚本混放同一目录。
- **共享代码**：`scripts/lib/router-ssh.py`（SSH、配置解析）由各脚本用 `importlib.util.spec_from_file_location` 加载；`parse-channel-list.py` 作为模块被 `refetch-channel-list.py` 复用（`parse_channels()` / `sanitize()` / `write_outputs()`）。
- **测试**：`tests/test_build_playlist.py`（unittest，stdlib）覆盖 `build-playlist.py` 的规则校验/组播地址校验/输出契约/基线非法行 die 口径，在仓根 `python -m unittest discover -s tests -v` 运行；修改 `scripts/iptv/build-playlist.py` 后必须先跑该测试再同步副本。`run-daily.py` / `archive_m3u.py` / `common.py` 的回归测试（约 50 例）在 PC 工作区 `epg/tests/`，不入库（依赖 iptv 仓路径与工作区脚本）；`run-daily.py` 仅存在于 `buildyuan/iptv`（路由器主流程，非同源文件）。
- **脚本头部**：每个脚本有一行 `#!/usr/bin/env python3`、`# -*- coding: utf-8 -*-`、docstring（原理、用法、退出码、注意）。

### 1.1 与 buildyuan/iptv 的上下游关系（同源文件，必须同步）

![脚本与配置模板上下游关系](docs/images/script-upstream-downstream.svg)

- **上游源码**：本仓的 `scripts/iptv/parse-channel-list.py`、`scripts/iptv/build-playlist.py` 与 `config/playlist-rules.example.json`、`config/stb-auth-params.example.json`。
- **部署副本**：`buildyuan/iptv` 仓库的 `router-scripts/playlist/` 同名脚本与 `config/` 同名模板，供 OpenWrt 路由器独立运行（无 git，必须自包含，不能删除）。
- **同步规则**：修改任一处必须同步另一处。两份脚本除用法示例路径（`scripts/iptv/...` ↔ `router-scripts/playlist/...`）外保持一致（路径归一后 `diff` 应为空）；两份配置模板保持字节一致。只改本仓不改 `buildyuan/iptv`（或反之）都视为未完成。
- **范围**：只有上列 2 个脚本 + 2 个模板同源；本仓的 `scripts/capture/`、`scripts/epg/`、`scripts/iptv/refetch-channel-list.py`、`scripts/iptv/diff-channels.py`、`scripts/lib/` 仅在本仓，`buildyuan/iptv` 的 `router/`、`install/` 脚本仅在该仓。
- 维护顺序：先改上游（本仓）→ 同步副本到 `buildyuan/iptv` → 按该仓 `docs/00-router-ops.md` §6.3 部署到路由器 `/etc/iptv`。

## 2. 脚本职责表

| 脚本 | 运行方 | 输入 | 输出 | 副作用 | 退出码 |
|---|---|---|---|---|---|
| `scripts/lib/router-ssh.py` | 被导入 | env 文件 / 环境变量 | `load_settings` / `connect` / `run` / `run_bytes` | 无（只建 SSH 连接） | 抛异常 |
| `scripts/capture/capture-ctl.py` | 电脑 → SSH 路由器 | `--env`；子命令 + `--out-dir` | 终端摘要；`pull` 写 `capture/pcap/capture_*.pcap` | **改路由器临时网桥**：`start` 停 `itv`/`igmpproxy`、建 `br-capture`、开 `tcpdump`；`pull` 停抓包并清理 `/tmp/epg_capture*`；`restore` 还原并自检 | 0 成功 / 1 自检或拉取失败 / 2 SSH/配置错误 |
| `scripts/capture/parse-http.py` | 电脑 | `pcap...`、`--ports`、`--out` | `r_*.txt/.bin`、`q_*.txt`、`index.txt`、`summary.txt` | 只写 `--out` 目录 | 0 |
| `scripts/iptv/parse-channel-list.py` | 电脑 | 频道列表 HTML（或作为模块被调用） | `channels.json`、`channels-all.m3u`、`channels-main.m3u`、`channels-main.txt` | 只写 `--out` 目录 | 0 / 1 未解析到频道 |
| `scripts/iptv/refetch-channel-list.py` | 电脑 → SSH 路由器 | `--env`、`--params`（默认 `AUTH_PARAMS`）、`--out`、`--save-html` | 同上（覆盖到 `--out`）；与旧 `channels.json` 做新增/消失 diff | 路由器：临时 `ip rule add ... table ITV_TABLE`（trap 删除）、`wget` 访问 EPG、`/tmp/rf_*` 临时文件（结束时删） | 0 / 1 认证或拉取失败 / 2 配置错误 |
| `scripts/iptv/build-playlist.py` | 电脑 | `--channels channels.json`、`--rules`（可选）、`--out-dir`、`--basename`、`--fcc-name`、`--include-pip`、`--baseline-dir`（方案 B 增量） | `dx.txt`、`dx.m3u`（同目录，LF）；配置 `fcc_m3u_addr_template` 时额外输出 `fcc.m3u`（LF） | 只写 `--out-dir`；`--baseline-dir` 时读入目录内 `<basename>.txt/.m3u` | 0 / 1 输入错误 / 2 规则或参数错误 |
| `scripts/epg/refetch-epg.py` | 电脑 → SSH 路由器 | `--env`、`--params`、`--out`、`--limit`（冒烟） | `official-epg.json` | 同上的临时规则；`/tmp/epg_rf*`（结束时删）；路由器上循环 `wget` N 次（N≈百余） | 0 / 1 / 2 |
| `scripts/iptv/diff-channels.py` | 电脑 | `--captured channels.json`、`--playlist txt|m3u`、`--report` | 终端摘要或 Markdown 报告 | 只写 `--report` | 0 |
| `scripts/epg/diff-epg.py` | 电脑 | `--epg official-epg.json`、`--playlist`、可选 `--xmltv`、`--alias`、`--report` | 同上 | 只写 `--report` | 0 |

重放脚本内置的临时规则一律 `trap 'ip rule del to <node> lookup <ITV_TABLE> priority <PRIO>' EXIT`；若中途异常，需提示用户在路由器上 `ip rule | grep <ITV_TABLE>` 确认无残留。

## 3. 配置变量（`config/capture.env`）

| 变量 | 默认（示例） | 用途 |
|---|---|---|
| `ROUTER_HOST` / `ROUTER_SSH_USER` / `ROUTER_SSH_PORT` / `ROUTER_SSH_KEY` / `ROUTER_SSH_PWD` | `192.168.31.1` / `root` / `22` / `~/.ssh/id_ed25519` / 空 | SSH（密钥优先，密码兜底） |
| `ITV_PORT` / `STB_PORT` / `LAN_BRIDGE` / `ITV_BRIDGE` / `ITV_IFACE` / `ITV_TABLE` | `lan1` / `lan2` / `br-lan` / `br-itv` / `itv` / `100` | 路由器 ITV 层命名 |
| `CAPTURE_BRIDGE` / `CAPTURE_OUT` / `CAPTURE_ROTATE_MB` / `CAPTURE_ROTATE_FILES` / `STB_MAC` | `br-capture` / `/tmp/epg_cap.pcap` / `8` / `3` / 必填 | 抓包参数 |
| `IGMPPROXY_INIT` | `/etc/init.d/igmpproxy` | 抓包时停、恢复时启 |
| `EPG_RULE_PRIO` | `999` | 重放时临时规则优先级 |
| `EPG_CATEGORY_ID` | 必填（32 位数字，从抓包抄） | 直播频道列表 `categoryId` |
| `EPG_LIVE_PATH` / `EPG_PROG_PATH` | 见示例 | EPG 两个接口路径（以抓包为准） |
| `AUTH_PARAMS` | `config/stb-auth-params.json` | 认证参数 JSON |
| （独立文件）`playlist-rules.json` | 见 `config/playlist-rules.example.json` | 清洗规则：drop/rename/address_names/merge_4k/extra_backup/tvg_aliases/replay_* 等（本地私有，已忽略） |

参数文件 schema 见 `config/stb-auth-params.example.json`；`epg.node` 是 `ip:port`；`form.UserID` 为原始账号（脚本内部按抓包规律：ValidAuthentication 用二次编码、频道表用一次编码）。

## 4. 数据契约

- **`capture/channels/channels.json`**：数组；每项 `{number, name, channel_id, multicast, is_hd, timeshift, timeshift_len, has_timeshift_url, pip, group}`；**不得**包含 `TimeShiftURL` 或任何 Token。
- **`capture/epg/official-epg.json`**：对象；顶层 `{fetched_at, partial, channel_total, fetched_channels, channels_with_programs, total_programs, days[], channels[]}`；每个 channel：`{index, name, channel_id, definition, sort, program_count, query_end, programs[]}`；program：`{name, start, end, day, id, code, type}`。`--limit` 时 `partial=true`。
- **`capture/playlist/dx.txt`**：`分组,#genre#` 行 + 每条地址一行 `名称,rtp://ip:port`（LF）；**`dx.m3u`** 以 txt 的频道/地址/顺序为准重建：`#EXTM3U` + `#EXTINF:-1 tvg-name="..." group-title="..."[ catchup="default" catchup-source="<rtsp>?playseek=..."] ,显示名` + 地址行（LF）；规则配置 `fcc_m3u_addr_template` 时同目录额外生成 **`fcc.m3u`**（与 dx.m3u 除地址行——rtp2httpd+FCC 单播——外逐行一致）。`--baseline-dir` 模式下输出会保留基线独有频道/地址/顺序，m3u 继承基线 catchup-source/tvg-name。
- **`capture/http/index.txt`**：`文件名 | 状态行 | content-type | 编码 | raw字节 | 解码字节 | 请求方法 | 请求路径 | 片段`。第 k 响应与第 k 请求的配对不可全信（keep-alive 错位），按正文内容找。
- **`capture/http/` 文件命名**：`r_<server_ip_下划线>_<serverport>_<clientport>_<nn>.txt|.bin`、`q_<client_ip_下划线>_<sport>_<serverport>_<nn>.txt`。

## 5. 标准执行序列（Recipes）

**A. 只解析现有 pcap（不碰路由器）**

```bash
python3 scripts/capture/parse-http.py <pcap...> --ports 8082,33200 --out capture/http
grep -l "ChannelCount" capture/http/r_*.txt
python3 scripts/iptv/parse-channel-list.py <那个响应文件> --out capture/channels
python3 scripts/iptv/build-playlist.py --channels capture/channels/channels.json --rules config/playlist-rules.json --out-dir capture/playlist
python3 scripts/iptv/diff-channels.py --captured capture/channels/channels.json --playlist <txt|m3u> --report capture/report/channels-diff.md
```

**B. 抓包全流程**：`capture-ctl.py start` → 用户操作机顶盒（断电重启、开 EPG 页、**别看直播**）→ `pull` → `restore`（必须两项 CHECK OK）→ 解析。若用户仅要参数文件：从 `capture/http/q_*` 找 `ValidAuthenticationHWCTC` 与 `getchannellistHWCTC` 请求体填 `config/stb-auth-params.json`。

**C. 重放刷新**：确认 `config/stb-auth-params.json` 已填、`EPG_CATEGORY_ID` 已填 → 先 `refetch-epg.py --limit 5 --out /tmp/epg_smoke` 冒烟 → 再全量；`FAIL_AUTH`/`resignon` → 告知令牌过期需重抓（`docs/04 §4`），不要反复重试。

**D. 对比**：`diff-channels.py`（地址级）与 `diff-epg.py`（名称归一，可 `--alias`、`--xmltv`）。

## 6. 修改与扩展规则

1. **新增脚本**：按域放进对应目录——`scripts/iptv/`（频道表相关）、`scripts/epg/`（节目单相关）；两者共用的抓包/解析工具放 `scripts/capture/`，共享逻辑放 `scripts/lib/`。kebab-case 命名，带 docstring（原理/用法/退出码/注意）；同步更新 `README.md` 的表格与 `AGENTS.md` 的职责表。
2. **参数化**：任何随时间/地点/账号变化的值都必须走 `--env`/`--params`/命令行参数，不得写进脚本常量；新增配置项先加到 `config/capture.env.example` 并在文档说明。频道名/地址/回看 URL 等清洗规则放 `config/playlist-rules.json`（模板 `.example.json`），**不得写进 `build-playlist.py` 代码**。
3. **不引入重依赖**：电脑侧只允许 Python 标准库 + `paramiko`；路由器侧只用固件已有的 `tcpdump`/`wget`/`ip`/`brctl`/`sh`（不要假设路由器有 python/jq/git）。
4. **写远程 shell 时**：变量用 `shlex.quote` 或模板替换前做白名单校验；规则必须 `trap` 清理；临时文件用 `/tmp/...` 固定前缀并在结束时删除；失败时也要清理。
5. **输出可机读**：日志里保留稳定英文标记（`CHECK ...: OK/FAIL`、`FAIL_AUTH`、`DONE`、`ChannelCount`）；退出码保持 0/1/2 语义不变。
6. **敏感检查**：改完跑 `docs/07 §3` 的三条 grep；不要把 `capture/` 或 `config/*.env|*params.json` 加入 git。
7. **兼容既有数据**：`channels.json` 与 `official-epg.json` 字段只增不删；新增字段需在 `docs/05` 与本节第 4 条同步说明。

## 7. 已知约束与高频错误（处理前先看）

- `wget` 必须带 cookie jar：认证与后续请求同一会话；否则 `resignon` 或 0 字节；
- 频道表接口缺 `tempKey`/`stbid` 或被拒：检查 ④ 表单字段；节点 IP 写死会随会话漂移失效；
- `Authenticator` 是 256 hex，由固件生成；参数过期只能重抓；
- 抓包期间播放视频会冲掉轮转 pcap；`/tmp` 重启即丢；
- 播放列表里的 4K 地址可能有两路（主/备），别按名称去重误判；
- `diff-channels.py` 不做任何“购物频道”过滤——是否忽略由用户决定；
- `parse-http.py` 的 index 请求列仅供参考，find 数据请用内容 grep。

## 8. 提交前自检

```bash
python -m py_compile scripts/*/*.py
git ls-files | grep -Ei 'capture\.env$|stb-auth-params\.json$|\.pcap$|channels.*\.json$|official-epg.*\.json$'   # 应为空
git grep -nE '([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}|@ITV|Users/|C:/'   # 只应命中占位符
git diff --stat
```

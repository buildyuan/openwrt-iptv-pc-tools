# openwrt-iptv-pc-tools

**在 OpenWrt 路由器上抓取 / 重放运营商 IPTV 的机顶盒认证、官方频道表与 EPG 节目单：抓包网桥、pcap→HTTP 解析、认证重放、差异报告一站式的脱敏工具集。**

- 适用：光猫独立 iTV 口 + OpenWrt 路由器（已做 ITV 隔离 / IPoE 克隆机顶盒身份）+ CTC/SmartEPG 体系机顶盒
- 运行位置：**抓包与重放全部由路由器完成**（`tcpdump` / `wget`），电脑只负责编排、解析与出报告（Python 3 + paramiko）
- 与配套仓库 `openwrt-iptv-playbook` 搭配使用（后者负责路由器上的 ITV 隔离与回看路由）

> ⚠️ **脱敏声明**：本仓库中出现的账号、MAC、STBID、Token、节点 IP、域名、频道名/节目名均为占位符或示例。
> 真实凭据只保存在本地 `config/capture.env` 与 `config/stb-auth-params.json`（均被 `.gitignore` 忽略），**禁止提交**。
> 合规边界见 [`docs/07-redaction-and-compliance.md`](docs/07-redaction-and-compliance.md)。

---

## 0. 30 秒速览

| 你想干什么 | 用什么 | 产物 |
|---|---|---|
| 抓机顶盒的认证 / 频道表 / 节目单流量 | `scripts/capture/capture-ctl.py start|pull|restore` | `capture/pcap/capture_*.pcap` |
| 把 pcap 解成可读 HTTP 报文（chunked+gzip） | `scripts/capture/parse-http.py` | `capture/http/r_*`、`q_*`、`index.txt` |
| 频道列表页面 → 结构化频道表 | `scripts/iptv/parse-channel-list.py` | `capture/channels/channels.{json,m3u,txt}` |
| 不用机顶盒，重放认证刷新官方频道表 | `scripts/iptv/refetch-channel-list.py` | 同上（带前后 diff） |
| 重放认证批量抓官方 EPG（当天节目单） | `scripts/epg/refetch-epg.py` | `capture/epg/official-epg.json` |
| 抓取到的频道表清洗成 dx.txt / dx.m3u / fcc.m3u | `scripts/iptv/build-playlist.py` | `capture/playlist/dx.{txt,m3u}`、`fcc.m3u` |
| 抓取结果 vs 现有播放列表 / XMLTV | `scripts/iptv/diff-channels.py`、`scripts/epg/diff-epg.py` | Markdown 差异报告 |

## 1. 它能做什么、不做什么

**做：**
- 把路由器的 ITV 口临时桥接到机顶盒口，只抓机顶盒单播流量（排除组播与广播），可恢复原状；
- 解析 `HTTP/1.1` keep-alive + `Transfer-Encoding: chunked` + `Content-Encoding: gzip` 的响应；
- 从频道列表页面解析出频道号、名称、组播地址、回看标记、画中画标记等；
- 利用抓包得到的认证参数（重放，非破解）在路由器上向 EPG 节点请求：刷新官方频道表、拉取直播频道列表与逐频道节目单；
- 将抓取结果与现有播放列表、XMLTV 进行地址级/名称级差异对比。

**不做：**
- 不改光猫、不破解固件、不计算或伪造 `Authenticator` / `tempKey`（只重放抓到的值）；
- 不做“同一光猫 iTV 口下双终端同时拨号”（实测不可行，见 `docs/06` 第 13 条）；
- 不内置“购物频道不收录”等业务过滤名单；不保证跨省/跨固件通用；
- 不把任何真实的频道表、节目单、抓包文件纳入版本管理。

## 2. 目录结构

```
openwrt-iptv-pc-tools/
├── README.md                  · 本文件（面向人）
├── AGENTS.md                  · 给 AI 助手的执行卡（约定、职责、输入输出、扩展规则）
├── LICENSE                    · MIT
├── requirements.txt           · 电脑侧依赖（仅 paramiko）
├── .gitignore / .gitattributes
├── config/
│   ├── capture.env.example        · 配置模板（复制为 capture.env 使用）
│   ├── stb-auth-params.example.json · 认证参数模板（复制为 stb-auth-params.json 使用）
│   └── playlist-rules.example.json  · 频道清洗规则模板（复制为 playlist-rules.json 使用）
├── scripts/
│   ├── lib/router-ssh.py            · 共享：路由器 SSH 小工具（配置来自 env / 环境变量）
│   ├── capture/                     · 共享抓包工具（IPTV / EPG 都用）
│   │   ├── capture-ctl.py           · start | stop | pull | restore | status
│   │   └── parse-http.py            · pcap → HTTP 请求/响应
│   ├── iptv/                        · IPTV 频道表脚本
│   │   ├── parse-channel-list.py    · 频道列表页面 → JSON / m3u / txt
│   │   ├── refetch-channel-list.py  · 重放认证，刷新官方频道表
│   │   ├── build-playlist.py        · 抓取频道表按规则清洗 → dx.txt / dx.m3u / fcc.m3u
│   │   └── diff-channels.py         · 抓取频道表 vs 播放列表
│   └── epg/                         · EPG 节目单脚本
│       ├── refetch-epg.py           · 重放认证，抓官方 EPG 直播频道列表 + 当天节目单
│       └── diff-epg.py              · 官方 EPG vs 播放列表 / XMLTV
├── docs/
│   ├── 01-architecture-and-topology.md · 拓扑、两种模式、数据流
│   ├── 02-capture-workflow.md          · 抓包操作手册（含排查表）
│   ├── 03-pcap-to-http-parsing.md      · pcap 解析原理与坑
│   ├── 04-auth-chain-and-replay.md     · 认证链、参数文件、重放约束
│   ├── 05-epg-endpoints-and-formats.md · 频道表 / EPG 接口与输出格式
│   ├── 06-lessons-and-pitfalls.md      · 20 条踩坑记录
│   └── 07-redaction-and-compliance.md  · 脱敏、自检、合规
└── examples/
    └── capture-session-walkthrough.md  · 一次完整流程的示意命令
```

仓库不包含任何输出目录；运行时产物统一落在 `capture/`（`pcap/`、`http/`、`channels/`、`epg/`、`report/`），
该目录已被 `.gitignore` 忽略。

## 3. 环境要求

**电脑（Windows / macOS / Linux 均可）**

| 项 | 要求 | 说明 |
|---|---|---|
| Python | 3.9+ | 只用标准库 + `paramiko` |
| 依赖 | `paramiko>=3.0` | `pip install -r requirements.txt` |
| SSH | 能免密登录路由器（密钥优先） | 也可配置密码兜底，不推荐 |

**OpenWrt 路由器（实测 24.10.x，aarch64，未在路由器上装 Python）**

| 项 | 要求 | 说明 |
|---|---|---|
| 已部署 ITV 隔离 | 有 `br-itv`、`itv`（IPoE 克隆机顶盒身份）、`table 100`、`igmpproxy` | 由 `openwrt-iptv-playbook` 提供 |
| `tcpdump` | 抓包用（`opkg install tcpdump`） | 过滤只保留机顶盒 MAC 单播 |
| `wget`（wget-ssl）或 `curl` | 重放用；`wget` 需要支持 `--post-data`、`--save-cookies`、`--load-cookies`、`--keep-session-cookies` | 固件自带 GNU wget 即可 |
| `/tmp` | tmpfs，建议 ≥ 40MB 可用 | 轮转总量 `CAPTURE_ROTATE_MB × CAPTURE_ROTATE_FILES` |
| 可选 | `brctl`（`ip link`/`bridge` 亦可）、`ubus`、`jsonfilter` | 用于状态与自检打印 |

## 4. 安装

```bash
git clone <你的仓库地址> openwrt-iptv-pc-tools
cd openwrt-iptv-pc-tools
python3 -m pip install -r requirements.txt

cp config/capture.env.example config/capture.env
cp config/stb-auth-params.example.json config/stb-auth-params.json   # 需要重放时才填真实值
```

`config/capture.env` 关键项（详见模板内注释）：

| 变量 | 含义 |
|---|---|
| `ROUTER_HOST` / `ROUTER_SSH_KEY` / `ROUTER_SSH_PWD` | 路由器 SSH 连接方式 |
| `ITV_PORT` / `STB_PORT` / `LAN_BRIDGE` / `ITV_BRIDGE` / `ITV_IFACE` / `ITV_TABLE` | 与你的 ITV 部署一致的网口与接口名 |
| `CAPTURE_BRIDGE` / `CAPTURE_OUT` / `CAPTURE_ROTATE_MB` / `CAPTURE_ROTATE_FILES` | 抓包网桥与轮转参数 |
| `STB_MAC` | 机顶盒 MAC（tcpdump 过滤条件） |
| `EPG_RULE_PRIO` / `EPG_CATEGORY_ID` / `EPG_LIVE_PATH` / `EPG_PROG_PATH` | 重放时的策略路由优先级与 EPG 接口参数 |
| `AUTH_PARAMS` | 认证参数 JSON 路径（默认 `config/stb-auth-params.json`） |

## 5. 使用示例

**(1) 抓包并取回**

```bash
python3 scripts/capture/capture-ctl.py start  --env config/capture.env
# 机顶盒断电重启 -> 打开 EPG 页面翻几个频道（不要播放视频）
python3 scripts/capture/capture-ctl.py pull   --env config/capture.env --out-dir capture/pcap
python3 scripts/capture/capture-ctl.py restore --env config/capture.env   # 期望 CHECK itv-ip: OK / CHECK igmpproxy: OK
```

完整步骤与排查见 [`docs/02-capture-workflow.md`](docs/02-capture-workflow.md)。

**(2) 解析 pcap → 找到频道表**

```bash
python3 scripts/capture/parse-http.py capture/pcap/capture_*.pcap --ports 8082,33200 --out capture/http
grep -l "ChannelCount" capture/http/r_*.txt
python3 scripts/iptv/parse-channel-list.py capture/http/r_<...>.txt --out capture/channels
```

**(3) 重放刷新频道表 / 官方 EPG**（需要先按 `docs/04 §4` 填好 `config/stb-auth-params.json` 与 `EPG_CATEGORY_ID`）

```bash
python3 scripts/iptv/refetch-channel-list.py --env config/capture.env --out capture/channels
python3 scripts/epg/refetch-epg.py --env config/capture.env --limit 5 --out /tmp/epg_smoke  # 冒烟
python3 scripts/epg/refetch-epg.py --env config/capture.env --out capture/epg             # 全量
```

**(4) 清洗抓取频道表 → dx.txt / dx.m3u / fcc.m3u**

规则写在本地 `config/playlist-rules.json`（模板 `config/playlist-rules.example.json`，已被 `.gitignore` 忽略）：

```bash
cp config/playlist-rules.example.json config/playlist-rules.json   # 按需填写
python3 scripts/iptv/build-playlist.py --channels capture/channels/channels.json \
    --rules config/playlist-rules.json --out-dir capture/playlist
```

清洗流程：跳过画中画/无组播条目 → 按地址固定名称 → 改名 → 合并 4K 源 → 同组同名合并 → 插入备用源 → 过滤/分组更名/排序 → 输出 `dx.txt`（`分组,#genre#` + `名称,地址`，始终 `rtp://` 组播）并以 txt 为准重建 `dx.m3u`（可选 catchup 回看模板、tvg-name 分离）。`dx.m3u` 地址行固定直出 `rtp://` 组播（原 `m3u_addr_template` 已废弃，配置非空值会报错）；可选 `fcc_m3u_addr_template`（如 `http://<ROUTER_LAN_IP>:5140/rtp/{addr}?fcc=<FCC_IP>:8027&fcc-type=huawei`）配置后额外输出 `fcc.m3u`（rtp2httpd+FCC 单播，频道/元数据/回看与 dx.m3u 一致）；`dx.txt` 与内部主键仍为组播 `IP:端口`。规则字段说明见脚本文档字符串与 `config/playlist-rules.example.json`。

**基线增量模式（方案 B）**：定时更新已有播放列表时，追加 `--baseline-dir <含 dx.txt/dx.m3u 的目录>`：以基线为底，只补充抓取表中新出现的官方地址（`extra_backup` 地址插第 2 位，其余追加）与新官方频道；基线已有地址与顺序、基线独有频道（本地台/第三方源）全部保留；m3u 继承基线已有地址的 catchup-source 与 tvg-name，新地址回退到同频道已有回看源。屏蔽兜底：`drop_names`/`drop_groups` 在基线合并后再兜一遍（`reapply_drops`），被屏蔽频道即使进了
基线也会被删（stdout 输出 `DROPPED_AFTER_MERGE`，路由器守卫据此调整基线计数）。安全闸：输出
频道数/地址数（扣除本次屏蔽删除量后）不得少于基线。

**(5) 差异报告**

```bash
python3 scripts/iptv/diff-channels.py --captured capture/channels/channels.json \
    --playlist /path/to/dx.txt --report capture/report/channels-diff.md
python3 scripts/epg/diff-epg.py --epg capture/epg/official-epg.json \
    --playlist /path/to/dx.txt --xmltv /path/to/epg.xml.gz --report capture/report/epg-diff.md
```

完整示意（含占位输出）见 [`examples/capture-session-walkthrough.md`](examples/capture-session-walkthrough.md)。

## 6. 输出物与数据格式

| 路径 | 内容 | 敏感级别 |
|---|---|---|
| `capture/pcap/capture_*.pcap` | 原始抓包 | 高（含会话凭据） |
| `capture/http/` | 解出的请求/响应正文、`index.txt`、`summary.txt` | 高 |
| `capture/channels/channels.json` | 脱敏频道表（无 `TimeShiftURL`） | 中（业务数据） |
| `capture/epg/official-epg.json` | 官方直播频道列表 + 当天节目单（带元数据） | 中 |
| `capture/report/*.md` | 差异报告（含真实频道名） | 中 |

字段说明见 [`docs/05-epg-endpoints-and-formats.md`](docs/05-epg-endpoints-and-formats.md)。

## 7. 注意事项

- **抓包会中断电视直播**：抓包模式下 `itv` 被停用、`lan2` 临时并入 `br-capture`，`restore` 后恢复；
- **`/tmp` 是内存盘**：抓包文件重启即丢；抓完立刻 `pull`；
- **认证参数会过期**：重放失败（`FAIL_AUTH` / `resignon`）时需重新抓包；有效期未知，实测 1–2 小时内可用；
- **EPG 节点会漂移、接口只给当天**：不要写死节点 IP；节目单只覆盖部分频道；
- **一个 iTV 口只认机顶盒身份**：不要尝试换 MAC 再拨第二条会话（实测不通）。

## 8. 常见问题

| 问题 | 处理 |
|---|---|
| `start` 说 `STB_MAC` 格式不对 | 编辑 `config/capture.env`，填真实 MAC（`AA:BB:CC:DD:EE:FF` 形态） |
| 抓不到 pcap / 抓不到认证 | 看 `docs/02 §6` 排查表；确认机顶盒断电重启、`STB_PORT` 正确 |
| `parse-http.py` 输出 0 responses | 检查 `--ports` 是否包含抓包里的端口（可先不加 `--ports` 全量解析） |
| `refetch-*.py` 报认证失败 | 参数过期或节点变了：按 `docs/04 §4` 重抓参数 |
| `restore` 后电视黑屏 | 等 20–30 秒或 `ifup itv` + `/etc/init.d/igmpproxy restart`；看 `logread` |
| `diff-epg.py` 命中数偏低 | 用 `--alias` 传别名 JSON（`{"播放列表名":"EPG名"}`），或检查名称后缀差异 |

## 9. 相关仓库

- `buildyuan/iptv`：成都电信 IPTV 组播列表（`dx.m3u` / `fcc.m3u` / `dx.txt`）。本仓库是其上游源码：`scripts/iptv/parse-channel-list.py`、`scripts/iptv/build-playlist.py` 与 `config/{playlist-rules,stb-auth-params}.example.json` 在 `buildyuan/iptv` 的 `router-scripts/playlist/` 与 `config/` 有同源部署副本，改一处必须同步另一处
- `openwrt-iptv-playbook`：OpenWrt IPTV 组播隔离与回看实战（独立网桥隔离 iTV 口、IPoE 获取地址、RTSP 回看路由自动跟随 DHCP 网关）——**本仓库的前置部署**
- `redmi-ax6-openwrt`：红米 AX6（RA69，高通 IPQ8071A）刷入 OpenWrt 24.10.8 的可断点续跑工具包

![脚本与配置模板上下游关系](docs/images/script-upstream-downstream.svg)

## 10. 脱敏与合规

- 本仓库所有示例值均为占位符；真实配置只存 `config/`（已忽略）。
- 仅对本人合法订购的账号与自有设备使用；不公开再分发运营商频道表/节目单数据。
- 发布前按 [`docs/07-redaction-and-compliance.md`](docs/07-redaction-and-compliance.md) 的清单自检。

## 许可

[MIT](LICENSE)

# 01 · 架构与数据流

## 1. 这个仓库解决什么问题

在运营商 IPTV（IPoE 接入 + CTC/SmartEPG 认证体系）环境下，机顶盒与 EPG 门户之间的
**认证参数、官方频道表、当天节目单**都只存在于专用网络里的 HTTP 流量中，而且：

- 频道表接口（`getchannellistHWCTC.jsp`）要求完成一整套认证链，并带会话 Cookie；
- 官方 EPG 接口（直播频道列表 + `channelProgData.jsp`）按 `channelIndex` 逐频道请求，
  节点 IP 会漂移，且只提供“当天”节目单；
- 这些流量走 ITV 专网，只能在已经接入 ITV 的路由器上抓取或重放。

本仓库把这几天的实战经验整理成一组**只读、可复现、已脱敏**的工具：

| 阶段 | 做什么 | 入口脚本 |
|---|---|---|
| 抓 | 在 OpenWrt 路由器上临时桥接 ITV 口与机顶盒口，抓机顶盒单播流量 | `scripts/capture/capture-ctl.py` |
| 拆 | pcap → TCP 流重组 → HTTP 请求/响应（chunked + gzip） | `scripts/capture/parse-http.py` |
| 解 | 频道列表页面 → 结构化频道表 JSON / m3u / txt | `scripts/iptv/parse-channel-list.py` |
| 洗 | 频道表 JSON + 本地清洗规则 → dx.txt / dx.m3u / fcc.m3u（改名、4K 合并、备用源、回看模板） | `scripts/iptv/build-playlist.py` |
| 重放 | 用抓包得到的认证参数，从路由器重放认证，刷新频道表 / 官方 EPG | `scripts/iptv/refetch-channel-list.py`、`scripts/epg/refetch-epg.py` |
| 对 | 抓取结果 vs 现有播放列表 / XMLTV，输出差异报告 | `scripts/iptv/diff-channels.py`、`scripts/epg/diff-epg.py` |

## 2. 拓扑与两种模式

前置：路由器已按配套仓库 `openwrt-iptv-playbook` 完成 ITV 隔离（独立网桥 `br-itv`
只含 `lan1`，`itv` 逻辑接口用机顶盒身份做 IPoE，专用路由表 `100`，`igmpproxy` 负责
组播转发）。

### 2.1 正常模式（平时 / 重放时）

```
光猫 iTV 口 ── lan1 ── br-itv ── itv(<ITV 地址>, table 100) ── igmpproxy(上游 br-itv)
                                                              │
机顶盒(抓包时用) / 电视 / PC ── lan2 / lan3 / WiFi ── br-lan ──┘(下游 br-lan)
```

重放时不需要动网桥：只在路由器上临时加一条策略路由

```
ip rule add to <EPG节点IP> lookup 100 priority 999     # 走 br-itv；用完立即删除
```

然后由路由器本机的 `wget` 完成认证与数据请求（PC 只通过 SSH 下发脚本、拉回结果）。

### 2.2 抓包模式（临时）

```
光猫 iTV 口 ── lan1 ─┐
                     ├── br-capture（纯二层网桥，不发地址）
机顶盒       ── lan2 ─┘        │
                               └── tcpdump 只抓“机顶盒 MAC 的单播帧”（排除组播/广播）
```

- 抓包期间 `itv` 接口被 `ifdown`、`igmpproxy` 被停掉、`lan2` 从 `br-lan` 临时摘走，
  所以**电视直播/回看会中断**，这是预期行为；
- 所有网桥变更都用 `ip link` 临时完成，不改 uci；`capture-ctl.py restore` 恢复原状；
- 抓包文件落在路由器 `/tmp`（内存盘，容量有限），必须及时 `pull`。

## 3. 数据流

```
(机顶盒上线/翻 EPG 页面)
        │  单播 HTTP（认证 / 频道表 / 门户 / 节目单）
        ▼
 br-capture ── tcpdump ──► /tmp/epg_cap.pcap*
        │  capture-ctl.py pull（gzip over SSH）
        ▼
 capture/pcap/capture_*.pcap
        │  parse-http.py（TCP 重组 + chunked/gzip 解码）
        ▼
 capture/http/{q_*,r_*,index.txt,summary.txt}
        │  找到 getchannellistHWCTC 响应 → parse-channel-list.py
        ▼
 capture/channels/{channels.json,channels-main.m3u,channels-main.txt}
        │
        ├─ build-playlist.py（按 rules 清洗 → capture/playlist/dx.txt + dx.m3u + fcc.m3u）
        ├─ refetch-channel-list.py（重放认证，刷新同一份数据，可做前后 diff）
        ├─ refetch-epg.py（重放认证 → 直播频道列表 + channelProgData → official-epg.json）
        └─ scripts/iptv/diff-channels.py、scripts/epg/diff-epg.py → Markdown 差异报告
```

## 4. 认证参数从哪来、到哪去

从抓包的认证请求/响应里可以整理出一份本地私有参数文件（`config/stb-auth-params.json`，
已被 `.gitignore` 忽略）：

| 参数 | 来源 | 作用 |
|---|---|---|
| `epg.eds` / `epg.node` | 抓包请求行里的主机（EDS 与它 302 到的 EPG 节点） | 重放目标（`node` 会随会话变化） |
| `form.UserID` | 认证表单 | 账号标识 |
| `form.Authenticator` | `ValidAuthenticationHWCTC.jsp` 请求体（固件函数生成的 256 hex） | 重放认证 |
| `form.userToken` / `form.*` | 认证表单 | 设备型号/版本/区域等字段 |
| `tempKey` | `getchannellist` 请求体（机顶盒 `identityEncode`，32 hex） | 拉频道表 |

重放只使用抓到的值，**不试图计算或破解** `Authenticator` / `tempKey`。令牌有效期未知，
过期后需重新抓包（见 `docs/04-auth-chain-and-replay.md`）。

## 5. 边界与不做的事

- 不修改光猫；不修改无法回滚的路由器配置（抓包网桥是临时 `ip link`，`restore` 可逆）；
- 不破解/暴力尝试运营商认证密钥；
- 不把真实频道表、节目单、认证参数、Cookie 提交进仓库或公开传播（合规见 `docs/07`）；
- 不保证跨省/跨版本通用：不同平台的字段名、路径（如 `liveplay_30`）和端口请以你自己的抓包为准。

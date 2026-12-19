# 02 · 抓包操作流程（路由器侧）

## 0. 前提检查

- 路由器已按 `openwrt-iptv-playbook` 配好 ITV 隔离：存在 `br-itv`、`itv`、`table 100`、`igmpproxy`；
- 已装 `tcpdump`（`opkg update && opkg install tcpdump`），`wget-ssl` 或 `curl`（固件通常自带）；
- 能通过 SSH 免密登录路由器（`config/capture.env` 中 `ROUTER_SSH_KEY` 指向私钥）；
- 知道机顶盒 MAC（`STB_MAC`），知道 `lan1`（接光猫 iTV 口）与 `lan2`（平时接电视/机顶盒）的物理口名；
- 机顶盒网线插在 `STB_PORT`（默认 `lan2`）上。

## 1. 配置文件

```bash
cp config/capture.env.example config/capture.env
# 编辑 config/capture.env：ROUTER_HOST / ROUTER_SSH_KEY / STB_MAC / 各网口名
```

`STB_MAC` 必须是 6 组冒号分隔的 16 进制；仍是占位符时脚本会直接拒绝执行（防误操作）。

## 2. 进入抓包模式

```bash
python3 scripts/capture/capture-ctl.py start --env config/capture.env
```

脚本会依次：

1. `ifdown itv`，`/etc/init.d/igmpproxy stop`（暂停路由器自己的 ITV 会话）；
2. 把 `ITV_PORT`、`STB_PORT` 从各自网桥摘出（`ip link set <port> nomaster`）；
3. 新建 `br-capture` 临时网桥并加入两个口（纯二层，不配地址）；
4. 启动 `tcpdump -i br-capture -s 0 -U -w /tmp/epg_cap.pcap -C 8 -W 3 '<过滤>'`；
   - 过滤：`ether host <STB_MAC> and not ether multicast and not ether broadcast`
   - 只看机顶盒单播流量，排除直播组播与广播风暴；
   - `-C 8 -W 3`：每文件 8MB、轮转 3 个（最多占 `/tmp` 24MB）。

可用 `capture-ctl.py status` 确认网桥成员、抓包进程与文件。

## 3. 机顶盒侧操作（5 分钟以内完成）

1. 机顶盒**断电重启**（等 5–10 秒再通电），让它重新走 DHCP / 认证；
2. 开机后**不要看直播、不要点播回看**——高码率单播视频会把轮转缓冲区冲掉；
3. 用遥控器打开 **EPG / 节目指南 / 节目单** 页面，翻几个频道，停留 10–30 秒；
4. 若要抓频道表：只到首页/直播列表页即可（认证与 `getchannellistHWCTC` 在开机时已发生）。

## 4. 停止并拉回 pcap

```bash
python3 scripts/capture/capture-ctl.py pull --env config/capture.env --out-dir capture/pcap
```

- 停掉 tcpdump → 逐个 `gzip -c` 经 SSH 拉回 → 本地保存为 `capture/pcap/capture_0.pcap` … →
  清理路由器 `/tmp` 临时文件；
- 注意：`/tmp` 是内存盘，路由器重启即丢；**抓完先 pull，再做任何重启**。

## 5. 恢复正常模式

```bash
python3 scripts/capture/capture-ctl.py restore --env config/capture.env
```

脚本会：删 `br-capture` → `ITV_PORT` 还给 `br-itv`、`STB_PORT` 还给 `br-lan` → `ifup itv` →
等待 10 秒 → 重启 `igmpproxy` → 打印网桥、`itv` 地址、规则数、`igmpproxy` 进程与自检结果
（`CHECK itv-ip: OK` / `CHECK igmpproxy: OK`）。

自检失败时：先 `ssh` 看 `ip -4 addr show br-itv`、`logread | tail -20`，再必要时执行
`ifup itv` 或重启路由器（配置都在 uci 里，重启可自愈）。

## 6. 排查表

| 现象 | 可能原因 | 处理 |
|---|---|---|
| `start` 报 STB_MAC 格式不对 | `config/capture.env` 还是占位符 | 填真实 MAC 后重试 |
| `/tmp` 没有 pcap 文件 | tcpdump 启动失败 / 网口名错 | `capture-ctl.py status`、看 `/tmp/epg_capture.log` |
| pcap 有但包很少 | 机顶盒没重启（旧会话未断）/ 抓错网口 / MAC 写错 | 断电重启机顶盒；核对 `brctl show br-capture` 两个口都在 |
| 解析不到认证响应 | 抓包窗口太短或轮转文件被视频流顶掉 | 缩小操作：只开机进首页，不播放视频；缩短抓包时间 |
| `restore` 后电视看不了直播 | `itv` 未重新拿到地址 / `igmpproxy` 未起 | 等 20–30 秒；`ifup itv`；`/etc/init.d/igmpproxy restart`；`logread` 排查 |
| `restore` 后 LAN 少了口 | `STB_PORT` 不在 `LAN_BRIDGE` | 核对 `config/capture.env` 的 `LAN_BRIDGE`、`STB_PORT` |

## 7. 提醒

- 抓包 pcap 里含机顶盒的会话凭据与 EPG 业务数据：只保存在本地 `capture/`（已 gitignore），不要上传网盘或提交仓库；
- 抓包期间不要用电视/手机看直播（ITV 已断，无法播放，且与抓包无关）；
- 若抓包期间路由器意外重启，`/tmp` 中的 pcap 会丢失，但网络配置会自动恢复为正常模式（网桥改动未落盘）。

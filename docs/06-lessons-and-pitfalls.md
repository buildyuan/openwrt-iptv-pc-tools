# 06 · 踩坑与经验清单

按“现象 → 原因 → 做法”记录，都是本项目实际踩过的。

## 抓包与网桥

1. **`start` 后抓不到任何包**
   - 原因：机顶盒没断电重启，旧会话还挂在旧网桥上；或 `STB_PORT` 位置插错、`STB_MAC` 抄错。
   - 做法：断电 5–10 秒再开；`capture-ctl.py status` 确认 `br-capture` 里两个口都在；核对机顶盒背面 MAC。

2. **抓到的 pcap 里只有零星心跳，没有认证请求**
   - 原因：认证发生在开机后几秒内；进 EPG 节目单页是另一波请求，两步操作要分开且都要落在抓包时间窗内。
   - 做法：先开机等首页稳定 → 开 EPG 页面翻几个频道 → 再 `pull`；不要开机前就点开视频。

3. **pcap 轮转文件被冲掉、找不到节目单**
   - 原因：抓包期间看了直播/点播，单播视频码率高（几 Mbps），很快写满 3×8MB 轮转。
   - 做法：抓包期间**不播放任何视频**；必要时调大 `CAPTURE_ROTATE_MB`/`CAPTURE_ROTATE_FILES`（注意 `/tmp` 是内存盘，默认总共 24MB）。

4. **路由器重启后 pcap 不见了**
   - 原因：`/tmp` 是 tmpfs，抓包文件在内存里；抓包用的 `br-capture` 也只是临时 `ip link`，重启即失。
   - 做法：抓完先 `pull`；重启后网络照旧（uci 未改），重新 `start` 即可。

5. **`pull` 报 “不是 gzip”**
   - 原因：SSH 登录后 shell 输出的提示符/告警混进了二进制流，或文件不存在 `gzip` 报错到 stdout。
   - 做法：脚本先 `ls -1` 列文件再逐个 `gzip -c <file>`；确认 `ROUTER_SSH_KEY` 登录的是干净的 root shell。

6. **恢复后电视不能看直播**
   - 原因：`itv` 没重新 `ifup` 成功，或 `igmpproxy` 没起来。
   - 做法：`capture-ctl.py restore` 会自检（`CHECK itv-ip`、`CHECK igmpproxy`）；失败时看 `ip -4 addr show br-itv`、`logread | tail`，手动 `ifup itv`、`/etc/init.d/igmpproxy restart`。

## 解析

7. **响应解码报 gzip 错误 / 正文是乱码**
   - 原因：先 chunked 后 gzip 的顺序搞反了。HTTP 的约定是：先应用 Content-Encoding（gzip），再套 Transfer-Encoding（chunked）；接收方先剥 chunked，再解 gzip。
   - 做法：参考 `parse-http.py` 的 `dechunk()` 与 `decode_encoding()`。

8. **按 index 的请求路径和响应内容对不上**
   - 原因：keep-alive 连接上多条请求/响应序号错位（100-continue、连接复用、抓包从连接中途开始）。
   - 做法：按内容定位（`grep -l ChannelCount r_*.txt`），index 里的请求列只作参考。

9. **频道表字段里出现“奇怪长串”**
   - 原因：`TimeShiftURL`（回看地址）自带会话参数/令牌，属敏感信息。
   - 做法：`parse-channel-list.py` 只保留 `has_timeshift_url` 布尔值，丢弃 URL；原始 HTML 留存本地且不入库。

10. **`gzip.decompress` 只接受完整 gzip 流**
    - 原因：有的响应是 `deflate`（zlib 或 raw deflate）或未压缩。
    - 做法：按 `Content-Encoding` 分支处理；`deflate` 先试 `zlib.decompress`，失败再试 `-15`（raw）。脚本已实现。

## 重放与认证

11. **认证返回 `FAIL_AUTH` / `resignon`**
    - 原因：`Authenticator` 等参数过期、`EPG 节点` 换了、或请求没带 Cookie。
    - 做法：`ValidAuthentication` 与频道表/节目单要在**同一个 cookie jar 会话**里做；节点 IP 从当年抓包或重新抓包确认；仍不行就按 `docs/04 §4` 重抓参数。

12. **频道表请求缺 `tempKey` 或 `stbid` 不对**
    - 原因：`tempKey` 来自机顶盒 `identityEncode`（32 hex，基本不变），`stbid` 是 STBID 的 6 位后缀；两者容易和 `userToken` 混。
    - 做法：`getchannellistHWCTC` 表单里的 `tempKey`/`stbid` 直接照抄 ④ 的请求体；不要拿 ② 的 `userToken` 当 `UserToken`。

13. **换 MAC / 静态 IP 都想“再弄一条 ITV 会话”**
    - 现象：同光猫 iTV 口下，路由器换新 MAC 拨 DHCP 完全无响应；静态 IP ARP 不通。
    - 结论：这条线路认机顶盒身份（MAC + Option60/61 + STBID），双终端同时在线在单 iTV 口下走不通；本仓库因此只做“重放原机顶盒会话”，不做双拨。

14. **策略路由忘记删**
    - 现象：路由器上残留 `ip rule to <EPG节点> lookup 100`，之后查问题时容易误判。
    - 做法：远程脚本统一 `trap 'ip rule del ...' EXIT`；用 `capture-ctl.py status` 观察；手工排查用 `ip rule | grep 100`。

15. **节点 IP 写死**
    - 现象：节点 IP 随会话调度变化，昨天能通不代表今天还能通。
    - 做法：`epg.node` 只是“本次会话”的目标；重抓后更新参数文件。脚本只在运行时加该 IP 的规则，不写全局静态路由。

## EPG 与比对

16. **官方 EPG 只有当天、覆盖不全**
    - 现象：百余个频道里常有数成当天无节目（部分地方台/本地台/专区没有），换天数据重拉。
    - 做法：把官方 EPG 当作“当天参考”，与列表做覆盖比对而不是当唯一来源；程序不假设固定数量。

17. **同一频道两路 4K 地址**
    - 现象：频道表里部分 4K 频道有两条组播地址，一条可能处于停播/备用状态。
    - 做法：比对按地址集合看，不按名称去重；若想把备用地址并进播放列表，按“主源在前、备用源随后、高清源最后”的既有写法插入（这是另一个仓库的产物逻辑，本仓库只报告差异）。

18. **购物频道“该不该收录”交给人工**
    - 现象：抓取表里会比成品多出 1–2 个本地购物频道。
    - 做法：`diff-channels.py` 如实列出，不内置过滤名单；由使用者按自己的约定决定是否忽略，并在报告中注明。

19. **XMLTV 与官方 EPG 命名体系不同**
    - 现象：同一频道在官方是“CCTV-1高清”，在 XMLTV 是“CCTV1”，在播放列表可能是“CCTV1”；本地台命名更不一致。
    - 做法：`diff-epg.py` 用归一函数 + 可选 `--alias JSON`；不要把某套具体命名写死进脚本。

20. **用连续脚本做“ITV → 抓包 → 解析 → 重放”时中断**
    - 原因：中间步骤失败（如抓包模式没恢复、规则残留、认证过期）时，直接继续跑后面的脚本会得到误导结果。
    - 做法：每一步都有退出码与自检输出；先看 `capture-ctl.py restore` 是否两项 OK，再继续重放。

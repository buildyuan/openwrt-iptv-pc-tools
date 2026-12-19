# 示例：一次完整的抓包 → 解析 → 重放 → 对比

> 全部为示意命令与脱敏后的占位输出（`<N>`、`<host>` 等）；你的真实数量、名称、IP 会不同。
> 前置：路由器已按 `openwrt-iptv-playbook` 配好 ITV；`config/capture.env` 已填好；
> 电视/机顶盒按 `docs/02` 准备就绪。

## 0. 环境

```bash
git clone <your-repo-url> openwrt-iptv-epg-capture && cd openwrt-iptv-epg-capture
python3 -m pip install -r requirements.txt
cp config/capture.env.example config/capture.env
# 按实际环境编辑 config/capture.env（路由器地址、SSH 私钥、STB_MAC、各网口名…）
```

## 1. 抓包（可选：仅当需要更新认证参数时才做）

```bash
python3 scripts/capture/capture-ctl.py start --env config/capture.env
```

示意输出：

```
=== capture:
  1234 root ... tcpdump -i br-capture -s 0 -U -w /tmp/epg_cap.pcap -C 8 -W 3 'ether host <STB_MAC> and not ...'
pid=1234
-rw-r--r-- 1 root root 0 ... /tmp/epg_cap.pcap0
=== bridge:
bridge name  bridge id  STP enabled  interfaces
br-capture   ...        no           lan1
                                       lan2
```

机顶盒操作：

1. 断电重启，等首页加载完；
2. 打开 EPG/节目指南页面，翻 2–3 个频道；
3. 回电脑执行 `pull`。

```bash
python3 scripts/capture/capture-ctl.py pull --env config/capture.env --out-dir capture/pcap
```

示意输出：

```
[pull] /tmp/epg_cap.pcap0 -> .../capture/pcap/capture_0.pcap (<N1> bytes, gz <n1>)
[pull] /tmp/epg_cap.pcap1 -> .../capture/pcap/capture_1.pcap (<N2> bytes, gz <n2>)
[pull] 共 2 个文件 / <N> 字节 -> .../capture/pcap
[pull] 路由器 /tmp 临时文件已清理。抓包已完成，请执行 restore 恢复正常 ITV 模式。
```

恢复路由器，确认自检通过：

```bash
python3 scripts/capture/capture-ctl.py restore --env config/capture.env
# 期望看到：
# CHECK itv-ip: OK
# CHECK igmpproxy: OK
```

## 2. 解析 pcap

```bash
python3 scripts/parse/parse-http.py capture/pcap/capture_*.pcap --ports 8082,33200 --out capture/http
```

示意输出：

```
TCP streams: <K>  requests: <R>  responses: <S>
输出目录: capture/http（index.txt 为索引，summary.txt 为统计）
```

找关键响应：

```bash
grep -l "isSucessed = true" capture/http/r_*.txt
grep -l "ChannelCount"      capture/http/r_*.txt
grep -l "getProgData"       capture/http/r_*.txt | head
```

从 `getchannellistHWCTC` 的响应生成结构化频道表（不需要重放）：

```bash
python3 scripts/parse/parse-channel-list.py capture/http/r_<...>.txt --out capture/channels
# 示意：total=<N> main=<M> pip=<P> multicast=<M2> timeshift_main=<T>
```

## 3. 从抓包整理认证参数（需要重放时才用）

从 `capture/http/q_*` 里找到 `ValidAuthenticationHWCTC.jsp` 与 `getchannellistHWCTC.jsp` 两个请求，
复制 `config/stb-auth-params.example.json` 为 `config/stb-auth-params.json` 并填值：

- `epg.eds` / `epg.node`：认证链里 302 的 EDS 与最终 EPG 节点（`ip:port`）
- `form.*`：③ 请求体的字段（`UserID`、`Authenticator`、`STBType`…）
- `tempKey`、`form.stbid`：④ 请求体的对应字段
- `EPG_CATEGORY_ID`（`config/capture.env`）：EPG 直播频道列表请求里的 `categoryId`

## 4. 重放刷新频道表

```bash
python3 scripts/replay/refetch-channel-list.py --env config/capture.env --out capture/channels
```

示意输出：

```
AUTH_OK
SIZE=<...>
ChannelCount','<N>'
解析到 <N> 条频道（常规 <M> / 画中画 <P>）-> capture/channels
```

## 5. 重放抓官方 EPG（先冒烟，再全量）

```bash
python3 scripts/replay/refetch-epg.py --env config/capture.env --limit 5 --out /tmp/epg_smoke
# 示意：直播频道 <N> 个（本次抓取 5 个）... partial=true

python3 scripts/replay/refetch-epg.py --env config/capture.env --out capture/epg
# 示意：直播频道 <N> 个（本次抓取 <N> 个），有节目 <M> 个，节目共 <T> 条，日期 ['<YYYY-MM-DD>']
```

## 6. 差异报告

```bash
# 抓取频道表 vs 现有播放列表
python3 scripts/report/diff-channels.py --captured capture/channels/channels.json \
    --playlist /path/to/dx.txt --report capture/report/channels-diff.md

# 官方 EPG vs 播放列表（可加 --xmltv 你的 XMLTV 文件）
python3 scripts/report/diff-epg.py --epg capture/epg/official-epg.json \
    --playlist /path/to/dx.txt --xmltv /path/to/epg.xml.gz --report capture/report/epg-diff.md
```

示意摘要：

```
captured=<N> main=<M> pip=<P> playlist=<L> overlap=<O> only_captured=<X> only_playlist=<Y>
epg_channels=<N> with_programs=<M> playlist=<L> hit=<h> empty=<e> miss=<m>
```

## 7. 收尾

- `capture/` 目录只留本地；不要提交（`.gitignore` 已忽略）；
- 若本次更新了 `config/stb-auth-params.json`，确认它仍在忽略列表；
- 需要时把报告（不含真实数据时）另存或手工整理后对外引用。

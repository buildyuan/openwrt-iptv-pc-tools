# 05 · 频道表与 EPG 接口格式

> 以下字段与路径来自一次真实抓包的归纳，仅作结构说明；示例值均为占位。不同省份/固件版本会有差异，**一切以你自己的抓包为准**。

## 1. 官方频道表（`getchannellistHWCTC.jsp` 响应）

响应是 HTML/JS 文本，含 `ChannelCount','<N>'`，以及 N 条：

```js
Authentication.CTCSetConfig('Channel','ChannelID="<id>" ChannelName="<名称>" UserChannelID="<号>" \
 ChannelURL="igmp://<组播IP>:<端口>" TimeShift="0|1" TimeShiftLength="<秒>" \
 TimeShiftURL="rtsp://...（带会话参数，敏感）" ChannelLocked="false" ChannelPurchased="true" \
 IsHDChannel="1|2" ChannelType="..." ...');
```

`parse-channel-list.py` 抽取并输出的字段（`channels.json`）：

| 字段 | 来源 | 说明 |
|---|---|---|
| `number` | `UserChannelID` | 频道号 |
| `name` | `ChannelName` | 频道名（可能带“高清”“4K”“画中画”等后缀） |
| `channel_id` | `ChannelID` | 平台内部 ID |
| `multicast` | `ChannelURL` 规整为 `rtp://ip:port` | 支持 `igmp://` 与 `rtp://` 两种写法 |
| `is_hd` | `IsHDChannel == "2"` | 抓包样本中“2”表示高清，仅供参考 |
| `timeshift` | `TimeShift == "1"` | 是否支持时移/回看；**每路地址各自标记** |
| `timeshift_len` | `TimeShiftLength` | 可回看时长（秒） |
| `has_timeshift_url` | `TimeShiftURL` 非空 | 只保留布尔值，**不保存 URL**（含会话令牌） |
| `pip` | 名称包含“画中画” | 全网组播的画中画频道，通常不纳入播放列表 |
| `group` | 按名称关键词推断 | 仅用于 m3u/txt 分组展示，可用 `--local-keywords` 调整 |

观察到的结构特征（供核对，不要写死）：

- 常规频道与“画中画”频道混在同一个列表里；画中画数量可达总条数的 1/4 左右；
- 同一频道可能对应多路地址（高清 + 4K，或同分辨率的主/备地址）；个别 4K 频道有两路备用地址；
- 并非所有频道都带组播地址（偶有仅 `rtsp://` 的点播型条目）；
- `TimeShift` 标记并不等于“实际一定可回看”；反过来也有平台未标记但可用回看的地址（取决于你的回看方案）。

## 2. 官方 EPG（直播频道列表 + 节目单）

EPG 节点上两个接口（路径以抓包为准，默认值见 `config/capture.env.example`）：

### 2.1 直播频道列表

```
GET /EPG/jsp/liveplay_30/en/channelListDataByTypeId.jsp?categoryId=<CATEGORY_ID>&stbType=<STBType>
Cookie: JSESSIONID=<...>
```

响应形如 `parent.getData({"code":0,"total":N,"dataList":[{...},...]})`。`dataList` 的顺序即
`channelIndex`（1..N），常见字段：

| 字段 | 说明 |
|---|---|
| `CHANNELID` | 平台频道 ID |
| `CHANNELNAME` | 频道名（常带“高清/4K”） |
| `CHANNELINDEX` | 序号（通常与位置一致） |
| `DEFINITION` | 清晰度（如 SD/HD/4K） |
| `BITRATE` / `sort` 等 | 码率、排序，随平台不同 |

`categoryId` 是一串 32 位数字，必须从抓包的请求参数里抄到 `EPG_CATEGORY_ID`；写错会得到空列表。

### 2.2 单频道当天节目单

```
GET /EPG/jsp/tools/JSPTools/channelProgData.jsp?channelIndex=<1..N>
Cookie: JSESSIONID=<...>
```

响应：

```html
<script>
  parent.getProgData([
    {"record_day":"YYYY-MM-DD","record_HourAndMinute":"HH:MM","record_name":"%E8%8A%82...",
     "record_id":"...","record_telecomcode":"...","record_beginTime":"HH:MM:SS",
     "record_endsTime":"HH:MM:SS","record_type":0}, ...
  ]);
  var queryEnd = 1;
</script>
```

| 字段 | 说明 |
|---|---|
| `record_name` | 节目名，URL 编码，需 `unquote` |
| `record_day` | 日期；**只返回当天** |
| `record_beginTime` / `record_endsTime` | 起止时间（HH:MM:SS） |
| `record_id` / `record_telecomcode` | 节目 ID / 32 位编码 |
| `record_type` | 类型枚举（占位） |
| `queryEnd` | 是否还有下一页（页面变量） |

### 2.3 实测结论（写脚本时务必考虑）

- 直播频道列表约百余个（数量随平台与时期变化，不要写死）；
- 逐个 `channelIndex` 请求时**部分频道当天无节目**（实测可达数成返回空数组/空页面）；
- 返回内容只有当天，不是多天回看 EPG；要做多天只能每天跑并留存；
- 该接口依赖会话 Cookie 与 ITV 专网可达，所以必须在路由器上重放（见 `docs/04`）。

## 3. 本仓库的输出格式

### `capture/channels/channels.json`

`parse-channel-list.py` / `refetch-channel-list.py` 输出，数组，每项字段见 §1。

### `capture/epg/official-epg.json`

`refetch-epg.py` 输出：

```json
{
  "fetched_at": "1970-01-01T00:00:00+08:00",
  "partial": false,
  "channel_total": 0,
  "fetched_channels": 0,
  "channels_with_programs": 0,
  "total_programs": 0,
  "days": ["YYYY-MM-DD"],
  "channels": [
    {
      "index": 1,
      "name": "<CHANNELNAME>",
      "channel_id": "<CHANNELID>",
      "definition": "<DEFINITION>",
      "sort": null,
      "program_count": 0,
      "query_end": 1,
      "programs": [
        {"name": "<节目名>", "start": "HH:MM:SS", "end": "HH:MM:SS",
         "day": "YYYY-MM-DD", "id": "...", "code": "...", "type": 0}
      ]
    }
  ]
}
```

`--limit N` 冒烟测试时 `partial=true`，`fetched_channels` 小于 `channel_total`。

## 4. 列表/EPG 比对口径

- **频道比对**（`diff-channels.py`）：按组播地址（去 `rtp://`/`igmp://` 前缀）比较；画中画不计入常规；
  不内置任何“购物频道”等过滤名单，由使用者自行解释；
- **EPG 比对**（`diff-epg.py`）：频道名做归一（去空格/连字符、去结尾“高清/超高清/标清/4K”、转大写），
  可用 `--alias` 补充人工别名；XMLTV 可选，支持 `.xml` 与 `.xml.gz`。

## 3. 频道表清洗 → dx.txt / dx.m3u / fcc.m3u（`build-playlist.py`）

输入为上一节 `channels.json`，规则全部来自本地 `--rules` JSON（模板 `config/playlist-rules.example.json`），脚本本身不内置任何频道名/地址/回看 URL。

处理顺序：

1. 跳过画中画与无组播地址的条目（`--include-pip` 或 `keep_pip: true` 可保留画中画），按 `group` 分组并保持输入顺序；
2. `address_names`：按组播地址钉死频道名（地址稳定、名称易变）；
3. `rename`：按名称改名（先归一名称，后续规则按最终名写）；
4. `merge_4k`：`{主频道: 4K频道}`，把 4K 频道地址前置并入主频道，移除 4K 条目；
5. 同组同名合并（保留首次出现位置，地址去重追加）；
6. `extra_backup`：`{频道名: 地址}` 备用源插到地址表第 2 位（已存在则跳过）；
7. `drop_names` / `drop_groups` 过滤，`group_rename` 合并分组，`group_order` 排序；
8. 写 `dx.txt`：`分组,#genre#` 行 + 每条地址一行 `名称,rtp://ip:port`（LF）；
9. 以 `dx.txt` 为准重建 `dx.m3u`：`#EXTM3U`（`epg_url` 非空时带 `x-tvg-url`） + `#EXTINF:-1 tvg-name="<tvg_aliases 或显示名>" group-title="<分组>"[catchup 属性],<显示名>` + 地址行（LF）。

回看属性：`replay_overrides[频道名]` → `replay_by_address[地址]` → 同频道其它地址的 `replay_by_address` 兜底；模板默认 ` catchup="default" catchup-source="{url}?playseek=${(b)yyyyMMddHHmmss}-${(e)yyyyMMddHHmmss}"`，可用 `catchup_template` 覆盖（必须保留 `{url}` 占位）。没有回看源则不写 catchup 属性。

输出默认落在 `capture/playlist/dx.txt` 与 `dx.m3u`（`--basename` 可改前缀，`--out-dir` 可改目录）；
规则配置 `fcc_m3u_addr_template`（含 `{addr}` 占位）时另产出 `fcc.m3u`——与 dx.m3u 同频道/元数据，
仅地址行按模板换成 rtp2httpd+FCC 单播；均为运行时产物，不入库。

### 3.1 基线增量模式（方案 B：`--baseline-dir`）

定时更新已有播放列表时使用：`--baseline-dir <dir>` 读取该目录下的 `<basename>.txt` 与 `<basename>.m3u` 作为基线（如 Gitee 仓库上现有 dx.txt/dx.m3u），清洗后的抓取表只做增量：

- 抓取表清洗出与基线同名的频道：**基线地址与顺序全部保留**，仅补充抓取表中新出现的地址（`extra_backup` 对应地址插到第 2 位，其余追加到末尾）；
- 基线有而抓取表没有的频道原样保留（如本地台、第三方汇总源）；
- 抓取表中的新官方频道追加到对应分组，分组名经 `baseline_group_map`（抓取分组 → 基线分组）映射；
- 同一抓取条目下各地址经 `address_names` 指向不同频道名时会按地址拆成多个频道块（例如同一原始名在官方表里分属两个频道）；
- m3u 沿用基线每个地址的 catchup-source 与频道的 tvg-name；新地址回退到同频道已有回看源（或 `replay_*` 规则）；
- 调用方应加安全闸：输出频道数/地址数不得少于基线，且不得异常暴增。

按地址钉名时，若同一原始频道名下的多个地址被映射到不同名称，会按地址拆分为多个频道块并保序输出。

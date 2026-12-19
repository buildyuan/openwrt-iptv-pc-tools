# 03 · pcap → HTTP 报文解析

## 1. 为什么自己拆

抓包得到的响应几乎都是下面这套组合，直接拿现成“按 Content-Length 拆包”的脚本会翻车：

- `HTTP/1.1 200 OK` + `Transfer-Encoding: chunked` + `Content-Encoding: gzip`；
- keep-alive 连接上同一 TCP 流里连续多个请求/响应；
- 认证/频道表页面本质是 HTML 里嵌 JS（`CTCSetConfig(...)`、`parent.getData(...)`），没有标准 JSON API。

`scripts/capture/parse-http.py` 做的事情：

1. 读经典 pcap（大小端都支持），按链路类型取 IPv4 包体（Ethernet / VLAN / SLL / loopback / raw）；
2. 只处理 TCP，按 `(src, sport, dst, dport)` 重组单向字节流（以 SYN 的 seq+1 为起点，缺口补 0）；
3. 在一对双向流里判断哪个方向是响应（首条报文是 `HTTP/1.x`），另一个方向按请求解析；
4. 切分 HTTP 消息：支持 `Transfer-Encoding: chunked`、`Content-Length`、无长度（close-delimited）、
   1xx/204/304 空响应；
5. 按 `Content-Encoding` 解 `gzip` / `deflate`；
6. 输出：每个响应一个文件、每个请求一个文件、`index.txt` 索引、`summary.txt` 统计。

## 2. 用法

```bash
# 只看认证/EPG 端口，输出到 capture/http
python3 scripts/capture/parse-http.py capture/pcap/capture_*.pcap \
    --ports 8082,33200 --out capture/http

# 不过滤端口（抓包文件只含机顶盒单播，连接数可控）
python3 scripts/capture/parse-http.py capture/pcap/capture_0.pcap --out capture/http
```

输出命名：

| 文件 | 含义 |
|---|---|
| `r_<server_ip>_<port>_<client_port>_<nn>.txt/.bin` | 第 nn 个响应正文（已解码）；文本类型为 `.txt`，其余 `.bin` |
| `q_<client_ip>_<sport>_<server_port>_<nn>.txt` | 第 nn 个请求（首行 + 正文） |
| `index.txt` | `文件名 \| 状态行 \| content-type \| 编码 \| 原始字节 \| 解码字节 \| 请求方法 \| 请求路径 \| 片段` |
| `summary.txt` | 连接 / 请求 / 响应计数 |

## 3. index 里的“第几条对第几条”不可全信

脚本按“同一条 keep-alive 连接上第 k 个响应 ≈ 第 k 个请求”写索引。实测中会遇到：

- 服务器先回 `100 Continue`（脚本会跳过，但序号可能偏一位）；
- 浏览器/机顶盒提前开多个并发连接，抓包从连接中途开始；
- 极端情况下前一个请求的响应被拆成多段或多请求共享连接。

**结论**：找数据时以**响应正文内容**为准（例如搜索 `ChannelCount`、`getProgData`、`getchannellistHWCTC`），
不要只凭 index 里的请求路径下判断。实用查找：

```bash
grep -l "ChannelCount" capture/http/r_*.txt
grep -l "getProgData"   capture/http/r_*.txt
grep -l "isSucessed"    capture/http/r_*.txt
```

## 4. 常见坑

| 坑 | 说明 |
|---|---|
| 直接把 chunked 正文当 gzip 解 | 先剥 chunked 头（长度行 + CRLF），再解 gzip；否则 `gzip.decompress` 报错 |
| 只看 Content-Length | keep-alive 或 chunked 响应没有 Content-Length，需要读到 `0\r\n\r\n` 或 chunk 结束标记 |
| 按 seq 最小值为流起点 | 抓包可能从已建立连接中途开始，起点应是当前最小 seq（脚本已兜底） |
| pcapng | 脚本只读经典 pcap；先把 pcapng 转换或用 `tcpdump -r in.pcapng -w out.pcap` 重写 |
| 抓包时间点不对 | 认证与频道表发生在机顶盒开机后几秒内；节目单发生在打开 EPG 页面时，两者需要分开操作并留足时间 |

## 5. 产物敏感提示

`capture/http/` 里包含完整 Cookie、`Authenticator`、`UserToken`、账号标识与 EPG 业务内容。
它只用于本地分析；`capture/` 已被 `.gitignore` 忽略，不要复制进仓库或发到聊天/论坛。

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把抓包得到的 pcap 拆成 HTTP 请求/响应报文（支持 chunked + gzip/deflate）。

为什么不用现成工具：认证与 EPG 接口的响应是 HTTP/1.1 keep-alive + Transfer-Encoding: chunked
+ Content-Encoding: gzip，普通按 Content-Length 拆包的脚本会解不开；而这两类响应里
恰恰藏着频道表与节目单。本脚本自己做 TCP 流重组与 HTTP 消息切分。

用法：
  python3 scripts/capture/parse-http.py capture/pcap/capture_0.pcap capture/pcap/capture_1.pcap \
      --out capture/http
  python3 scripts/capture/parse-http.py capture/pcap/*.pcap --ports 8082,33200 --out capture/http

输出（--out 目录）：
  r_<server_ip>_<port>_<clientport>_<nn>.txt|.bin   每个响应正文（已解 chunked / gzip）
  q_<client_ip>_<sport>_<serverport>_<nn>.txt       每个请求（首行 + 正文，POST 表单可读）
  index.txt                                          每行一个响应：文件名 | 状态行 | 类型 | 编码 |
                                                     原始字节 | 解码字节 | 请求方法 | 请求路径
  summary.txt                                        连接与解析统计

注意：
  * keep-alive 连接上请求/响应按“第 k 条对第 k 条”配对，个别服务器提前 100-continue 或
    连接复用时可能错位——以正文内容为准，不要只信 index 里的请求路径；
  * 产物含完整 Cookie / UserToken 等会话凭据，只保存在本地，不要提交（.gitignore 已忽略）。"""
import argparse
import gzip
import os
import re
import struct
import sys
import zlib
from collections import defaultdict

HTTP_START = re.compile(rb"(HTTP/1\.[01] \d{3}[^\r\n]*|(?:GET|POST|HEAD|PUT|OPTIONS) [^\r\n]* HTTP/1\.[01])")


def iter_packets(path):
    """逐包读取经典 pcap（支持大小端），产出 (linktype, bytes)。"""
    with open(path, "rb") as f:
        gh = f.read(24)
        if len(gh) < 24:
            return
        magic = gh[:4]
        if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
            endian = "<"
        elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
            endian = ">"
        else:
            raise ValueError(f"{path}: 不是经典 pcap（magic={magic!r}）；pcapng 请先转换")
        linktype = struct.unpack(endian + "I", gh[20:24])[0] & 0x0FFFFFFF
        while True:
            h = f.read(16)
            if len(h) < 16:
                break
            _ts, _tus, caplen, _origlen = struct.unpack(endian + "IIII", h)
            yield linktype, f.read(caplen)


def extract_ipv4(pkt, linktype):
    """从链路层帧里取出 IPv4 包体，返回 (src, dst, proto, payload) 或 None。"""
    if linktype == 1:                       # Ethernet
        if len(pkt) < 14:
            return None
        etype = struct.unpack(">H", pkt[12:14])[0]
        off = 14
        while etype in (0x8100, 0x88A8, 0x9100) and len(pkt) >= off + 4:   # VLAN / QinQ
            etype = struct.unpack(">H", pkt[off + 2:off + 4])[0]
            off += 4
        if etype != 0x0800:
            return None
    elif linktype == 113:                   # Linux cooked (SLL)
        if len(pkt) < 16 or struct.unpack(">H", pkt[14:16])[0] != 0x0800:
            return None
        off = 16
    elif linktype == 276:                   # Linux cooked v2
        if len(pkt) < 20 or struct.unpack(">H", pkt[0:2])[0] != 0x0800:
            return None
        off = 20
    elif linktype in (0, 108):              # BSD loopback
        if len(pkt) < 4:
            return None
        fam = struct.unpack("<I", pkt[:4])[0]
        if fam not in (2,):
            return None
        off = 4
    elif linktype == 101:                   # Raw IP
        off = 0
    else:
        return None
    ip = pkt[off:]
    if len(ip) < 20 or (ip[0] >> 4) != 4:
        return None
    ihl = (ip[0] & 0x0F) * 4
    total = struct.unpack(">H", ip[2:4])[0]
    if ihl < 20 or total < ihl:
        return None
    return (f"{ip[12]}.{ip[13]}.{ip[14]}.{ip[15]}",
            f"{ip[16]}.{ip[17]}.{ip[18]}.{ip[19]}",
            ip[9], ip[ihl:total])


def collect_streams(pcaps, ports=None):
    """重组每条 TCP 单向流，返回 (streams, syn)。streams[(src,sport,dst,dport)][seq] = payload。"""
    streams = defaultdict(dict)
    syn = {}
    for path in pcaps:
        for linktype, pkt in iter_packets(path):
            ip = extract_ipv4(pkt, linktype)
            if not ip or ip[2] != 6:        # 仅 TCP
                continue
            src, dst, _proto, pl = ip
            if len(pl) < 20:
                continue
            sp, dp, seq, _ack, off_flags = struct.unpack(">HHIIH", pl[:14])
            if ports and sp not in ports and dp not in ports:
                continue
            doff = ((off_flags >> 12) & 0xF) * 4
            flags = off_flags & 0x3F
            key = (src, sp, dst, dp)
            if flags & 0x02 and key not in syn:      # SYN 的 seq+1 是流起点
                syn[key] = (seq + 1) & 0xFFFFFFFF
            data = pl[doff:] if doff >= 20 else b""
            if data:
                streams[key][seq] = data
    return streams, syn


def build_stream(segs, start_seq=None):
    """按 seq 递增拼接字节流，填补空洞（缺口补 0，用于定位消息边界）。"""
    if not segs:
        return b""
    base = start_seq if start_seq is not None else min(segs)
    out = bytearray()
    cur = base
    for s in sorted(segs):
        d = segs[s]
        if s + len(d) <= cur:
            continue
        if s > cur:
            out += b"\x00" * (s - cur)
            cur = s
        out += d[cur - s:]
        cur = s + len(d)
    return bytes(out)


def dechunk(body):
    """解 Transfer-Encoding: chunked，返回 (解码后 body, 结束位置)；失败返回 (body, len(body))。"""
    out = bytearray()
    i, n = 0, len(body)
    while i < n:
        j = body.find(b"\r\n", i)
        if j < 0:
            break
        try:
            ln = int(body[i:j].split(b";")[0].strip(), 16)
        except ValueError:
            break
        i = j + 2
        if ln == 0:
            return bytes(out), min(n, i + 2)
        out += body[i:i + ln]
        i += ln + 2
    return bytes(out), n


def decode_encoding(body, enc):
    if not body:
        return b""
    enc = (enc or "").lower()
    if "gzip" in enc:
        try:
            return gzip.decompress(body)
        except Exception:
            pass
    if "deflate" in enc:
        try:
            return zlib.decompress(body)
        except Exception:
            try:
                return zlib.decompress(body, -15)
            except Exception:
                pass
    return body


def parse_http_stream(data):
    """从一条字节流里切出连续 HTTP 消息（请求或响应均可）。"""
    msgs = []
    i, n = 0, len(data)
    while i < n:
        m = HTTP_START.search(data, i)
        if not m:
            break
        start = m.start()
        hend = data.find(b"\r\n\r\n", start)
        if hend < 0:
            break
        head = data[start:hend].decode("latin1", "replace")
        lines = head.split("\r\n")
        first = lines[0]
        hdrs = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        bstart = hend + 4
        te = hdrs.get("transfer-encoding", "").lower()
        is_resp = first.startswith("HTTP/")
        status = int(first.split()[1]) if is_resp and len(first.split()) > 1 and re.fullmatch(r"[0-9]+", first.split()[1]) else 0
        method = first.split()[0] if not is_resp else ""
        if "chunked" in te:
            body, used = dechunk(data[bstart:])
            nxt = bstart + used
        elif "content-length" in hdrs:
            try:
                ln = max(0, int(hdrs["content-length"]))
            except ValueError:
                ln = 0
            body = data[bstart:bstart + ln]
            nxt = bstart + ln
        elif is_resp and (100 <= status < 200 or status in (204, 304)):
            body, nxt = b"", bstart
        else:
            body, nxt = data[bstart:], n
        msgs.append({
            "first": first, "headers": hdrs, "body_raw": body,
            "body": decode_encoding(body, hdrs.get("content-encoding", "")),
            "is_resp": is_resp, "method": method,
            "path": first.split()[1] if (not is_resp and len(first.split()) > 1) else "",
        })
        i = max(nxt, start + 1)
    return msgs


def safe_name_ip(ip):
    return ip.replace(".", "_")


def main(argv=None):
    ap = argparse.ArgumentParser(description="pcap -> HTTP 报文（chunked + gzip 支持）")
    ap.add_argument("pcaps", nargs="+", help="pcap 文件（可多个，按顺序合并流）")
    ap.add_argument("--out", default="capture/http", help="输出目录（默认 capture/http）")
    ap.add_argument("--ports", default="", help="只处理这些 TCP 端口（逗号分隔，例如 8082,33200）；留空=全部")
    args = ap.parse_args(argv)

    ports = {int(x) for x in args.ports.split(",") if re.fullmatch(r"[0-9]+", x.strip())} if args.ports else None
    for p in args.pcaps:
        if not os.path.isfile(p):
            raise SystemExit(f"[parse-http] 找不到输入文件: {p}")
    os.makedirs(args.out, exist_ok=True)

    streams, syn = collect_streams(args.pcaps, ports)

    # 建立流 → 消息缓存；每对双向连接只处理一次：
    # 先判断哪个方向是响应（首条为 HTTP/x.x），另一个方向解析出的才是请求
    index_lines = []
    stats = {"responses": 0, "requests": 0, "streams": len(streams)}
    done = set()
    for key in sorted(streams):
        src, sp, dst, dp = key
        rev_key = (dst, dp, src, sp)
        pair_id = (min(key, rev_key), max(key, rev_key))
        if pair_id in done:
            continue
        fwd_msgs = parse_http_stream(build_stream(streams[key], syn.get(key)))
        rev_msgs = parse_http_stream(build_stream(streams.get(rev_key, {}), syn.get(rev_key)))
        if fwd_msgs and fwd_msgs[0]["is_resp"]:
            resps, reqs, server, srv_port, cli_port = fwd_msgs, rev_msgs, src, sp, dp
        elif rev_msgs and rev_msgs[0]["is_resp"]:
            resps, reqs, server, srv_port, cli_port = rev_msgs, fwd_msgs, dst, dp, sp
        else:
            continue
        done.add(pair_id)

        reqs = [m for m in reqs if not m["is_resp"]]
        for k, r in enumerate(resps):
            if r["first"].startswith("HTTP/1.1 100"):
                continue
            qmsg = reqs[k] if k < len(reqs) else None
            ct = r["headers"].get("content-type", "")
            enc = r["headers"].get("content-encoding", "")
            te = r["headers"].get("transfer-encoding", "")
            ext = ".txt" if any(t in ct.lower() for t in ("text", "json", "javascript", "xml")) else ".bin"
            name = f"r_{safe_name_ip(server)}_{srv_port}_{cli_port}_{k:02d}{ext}"
            with open(os.path.join(args.out, name), "wb") as f:
                f.write(r["body"])
            snippet = ""
            if ext == ".txt":
                snippet = r["body"][:120].decode("utf-8", "replace").replace("\r", " ").replace("\n", " ")
            index_lines.append(" | ".join([
                name, r["first"][:40], ct[:40], (enc or te or "-")[:12],
                str(len(r["body_raw"])), str(len(r["body"])),
                (qmsg["method"] if qmsg else ""), (qmsg["path"][:160] if qmsg else ""),
                snippet[:80],
            ]))
            stats["responses"] += 1
        for k, m in enumerate(reqs):
            name = f"q_{safe_name_ip(dst if server == src else src)}_{cli_port}_{srv_port}_{k:02d}.txt"
            with open(os.path.join(args.out, name), "wb") as f:
                f.write((m["first"] + "\r\n").encode("latin1", "replace") + m["body_raw"])
            stats["requests"] += 1

    with open(os.path.join(args.out, "index.txt"), "w", encoding="utf-8") as f:
        f.write("# file | status | content-type | encoding | raw | decoded | req-method | req-path | snippet\n")
        for ln in index_lines:
            f.write(ln + "\n")
    with open(os.path.join(args.out, "summary.txt"), "w", encoding="utf-8") as f:
        for k, v in stats.items():
            f.write(f"{k}: {v}\n")
    print(f"TCP streams: {stats['streams']}  requests: {stats['requests']}  responses: {stats['responses']}")
    print(f"输出目录: {args.out}（index.txt 为索引，summary.txt 为统计）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

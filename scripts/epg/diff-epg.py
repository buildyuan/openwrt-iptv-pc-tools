#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对比官方 EPG（refetch-epg.py 的产物）与现有播放列表、以及可选的 XMLTV 节目单。

用法：
  python3 scripts/epg/diff-epg.py --epg capture/epg/official-epg.json \
      --playlist /path/to/dx.txt --report capture/report/epg-diff.md
  python3 scripts/epg/diff-epg.py --epg capture/epg/official-epg.json \
      --playlist /path/to/dx.txt --xmltv /path/to/e.xml.gz --report capture/report/epg-diff.md

口径：
  * 名称归一 `norm()`：去空格/连字符/下划线，去结尾“高清/超清/标清/超高清/4K”，转大写；
    （与工作区 epg/common.norm 口径不完全一致——那边还去“专区/画中画”等，本工具只做
    覆盖对比、不参与构建，勿把两者的命中结果互相引用）
  * m3u 地址行同时识别 rtp:// 与 http(s)://（fcc.m3u 是 rtp2httpd 单播地址，此前被
    静默忽略导致分组/频道语义不完整，R5-P2-7）；
  * 可选的 --alias JSON（{"播放列表名": "EPG 名"}）用于补充人工别名；
  * 只做集合与计数对比，不修改任何输入文件。"""
import argparse
import collections
import gzip
import json
import os
import re
import sys
import xml.etree.ElementTree as ET


def norm(s):
    s = (s or "").strip().replace(" ", "").replace("-", "").replace("－", "").replace("＋", "+").replace("_", "")
    s = re.sub(r"(超高清|高清|超清|标清)$", "", s)
    s = re.sub(r"4K$", "", s, flags=re.I)
    return s.upper()


def load_alias(path):
    if not path:
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_playlist(path):
    """返回 (OrderedDict[name] = group, 记录数)。支持 txt（分组）与 m3u。

    m3u 分支从 #EXTINF 的 group-title 解析分组；地址行识别 rtp:// 与 http(s)://
    （fcc.m3u 的 rtp2httpd 单播行此前不识别，R5-P2-7）。"""
    out = collections.OrderedDict()
    is_m3u = path.lower().endswith((".m3u", ".m3u.txt", ".m3u8"))
    with open(path, encoding="utf-8") as f:
        if is_m3u:
            cur = None
            for raw in f:
                line = raw.strip()
                if line.startswith("#EXTINF"):
                    cur = line.rsplit(",", 1)[-1].strip() if "," in line else line
                    if cur and cur not in out:
                        gm = re.search(r'group-title="([^"]*)"', line)
                        out[cur] = gm.group(1) if gm else ""
                elif re.match(r"^(rtp|https?)://", line, re.I):
                    cur = None
        else:
            grp = ""
            for raw in f:
                line = raw.strip()
                if not line:
                    continue
                if "#genre#" in line:
                    grp = line.split(",", 1)[0].strip()
                elif "," in line:
                    n = line.split(",", 1)[0].strip()
                    if n not in out:
                        out[n] = grp
    return out


def parse_xmltv(path):
    """解析 XMLTV（支持 .gz，也支持只给出频道而不含节目），返回 (频道名列表, 节目数统计, 日期范围)。"""
    op = gzip.open if path.lower().endswith(".gz") else open
    with op(path, "rb") as f:
        raw = f.read()
    try:
        root = ET.fromstring(raw)
        chan_names, id2name = [], {}
        for ch in root.findall("channel"):
            dn = ch.find("display-name")
            name = (dn.text or "").strip() if dn is not None else ch.get("id", "")
            id2name[ch.get("id", "")] = name
            if name:
                chan_names.append(name)
        counts = collections.Counter()
        days = set()
        nprog = 0
        for pr in root.findall("programme"):
            nprog += 1
            counts[id2name.get(pr.get("channel", ""), pr.get("channel", ""))] += 1
            st = pr.get("start", "")
            if len(st) >= 8:
                days.add(st[:8])
        return chan_names, dict(counts), sorted(days), nprog
    except ET.ParseError:
        # 超大或非严格 XML：退回正则
        text = raw.decode("utf-8", "replace")
        pairs = re.findall(r'<channel id="([^"]+)">\s*<display-name[^>]*>([^<]*)</display-name>', text)
        id2name = dict(pairs)
        chan_names = [n for _, n in pairs]
        progs = re.findall(r'<programme start="(\d{8})\d{6}[^"]*"[^>]*channel="([^"]+)"', text)
        counts = collections.Counter(id2name.get(cid, cid) for _, cid in progs)
        days = {d for d, _ in progs}
        return chan_names, dict(counts), sorted(days), len(progs)


def main(argv=None):
    ap = argparse.ArgumentParser(description="官方 EPG / XMLTV / 现有播放列表 差异报告")
    ap.add_argument("--epg", required=True, help="official-epg.json 路径（refetch-epg.py 产物）")
    ap.add_argument("--playlist", required=True, help="现有 txt / m3u 播放列表")
    ap.add_argument("--xmltv", default="", help="可选：XMLTV 文件（.xml 或 .xml.gz）")
    ap.add_argument("--alias", default="", help="可选：JSON 别名表（播放列表名 -> EPG 名）")
    ap.add_argument("--report", default="", help="可选：输出 Markdown 报告")
    args = ap.parse_args(argv)

    for p in [args.epg, args.playlist] + ([args.xmltv] if args.xmltv else []):
        if not os.path.isfile(p):
            raise SystemExit(f"[diff-epg] 找不到文件: {p}")

    with open(args.epg, encoding="utf-8") as f:
        epg_doc = json.load(f)
    epg_channels = epg_doc.get("channels", epg_doc if isinstance(epg_doc, list) else [])
    alias = load_alias(args.alias)
    playlist = load_playlist(args.playlist)

    epg_norm = {}
    for c in epg_channels:
        epg_norm.setdefault(norm(c.get("name", "")), c)

    def epg_hit(name):
        key = norm(alias.get(name, name))
        c = epg_norm.get(key)
        if c is None and name in alias:
            c = epg_norm.get(norm(alias[name]))
        return c

    lines = []
    add = lines.append
    add("# EPG 覆盖差异报告\n")

    withp = [c for c in epg_channels if c.get("program_count", 0) > 0]
    add("## 1. 官方 EPG（门户口径）")
    add(f"- 直播频道：{epg_doc.get('channel_total', len(epg_channels))} 个"
        f"（本次抓取 {epg_doc.get('fetched_channels', len(epg_channels))} 个"
        + ("，部分抓取" if epg_doc.get("partial") else "") + "）")
    add(f"- 有节目：{len(withp)} 个；无节目：{len(epg_channels) - len(withp)} 个；"
        f"节目总数：{sum(c.get('program_count', 0) for c in epg_channels)}")
    add(f"- 节目日期：{', '.join(epg_doc.get('days', [])) or '-'}（官方接口仅当天）\n")

    add("## 2. 官方 EPG vs 现有播放列表\n")
    hit, hit_empty, miss = [], [], []
    grp_stat = collections.OrderedDict()
    for name, grp in playlist.items():
        g = grp or "(未分组)"
        st = grp_stat.setdefault(g, [0, 0, 0])   # 总数, 有节目, 无节目
        st[0] += 1
        c = epg_hit(name)
        if c is None:
            miss.append(name)
            st[2] += 1
        elif c.get("program_count", 0) > 0:
            hit.append((name, c))
            st[1] += 1
        else:
            hit_empty.append(name)
            st[2] += 1
    add(f"- 播放列表频道（去重名称）：{len(playlist)} 个；官方 EPG 命中且有节目：{len(hit)}；"
        f"命中但当天无节目：{len(hit_empty)}；未命中（无该频道）：{len(miss)}\n")
    add("| 分组 | 频道数 | 有节目 | 无节目/未命中 |")
    add("|---|---|---|---|")
    for g, (a, b, c) in grp_stat.items():
        add(f"| {g} | {a} | {b} | {c} |")
    add("")
    if miss:
        add("**播放列表里没有官方 EPG 的频道**（多为专区/4K/本地频道，平台未提供节目单）：\n")
        add("> " + "、".join(miss[:60]) + ("…" if len(miss) > 60 else ""))
        add("")
    if hit_empty:
        add("**官方列表里有、但当天无节目**：\n")
        add("> " + "、".join(hit_empty[:60]) + ("…" if len(hit_empty) > 60 else ""))
        add("")
    pl_keys = {norm(alias.get(n, n)) for n in playlist}
    epg_only = [c["name"] for k, c in epg_norm.items() if k not in pl_keys]
    if epg_only:
        add(f"**官方 EPG 有、播放列表没有**（{len(epg_only)} 个）：\n")
        add("> " + "、".join(epg_only[:60]) + ("…" if len(epg_only) > 60 else ""))
        add("")

    if args.xmltv:
        x_names, x_counts, x_days, x_nprog = parse_xmltv(args.xmltv)
        x_norm = {norm(n): n for n in x_names}
        x_by_name = collections.defaultdict(int)
        for n, c in x_counts.items():
            x_by_name[n] += c
        x_hit = [n for n in playlist if norm(alias.get(n, n)) in x_norm]
        x_miss = [n for n in playlist if norm(alias.get(n, n)) not in x_norm]
        # 把 XMLTV 计数归一到 norm 名
        x_cnt_norm = collections.defaultdict(int)
        for n, c in x_counts.items():
            x_cnt_norm[norm(n)] += c
        add("## 3. XMLTV 对照\n")
        add(f"- XMLTV 频道：{len(set(x_names))} 个；节目：{x_nprog} 条；日期："
            f"{x_days[0] + ' ~ ' + x_days[-1] if x_days else '-'}"
            + (f"（{len(x_days)} 天）" if x_days else ""))
        add(f"- 覆盖现有播放列表（按名称）：{len(x_hit)} / {len(playlist)}；"
            f"有频道但 0 条节目：{sum(1 for n in x_hit if x_cnt_norm.get(norm(alias.get(n, n)), 0) == 0)}")
        if x_miss:
            add("\n**XMLTV 未覆盖的播放列表频道**（前 80 个）：\n")
            add("> " + "、".join(x_miss[:80]) + ("…" if len(x_miss) > 80 else ""))
        x_key = set(x_norm) | {norm(n) for n in x_names}
        epg_key = set(epg_norm)
        add(f"\n- 官方 EPG 与 XMLTV 名称交集：{len(epg_key & x_key)}；"
            f"仅官方 EPG 有：{len(epg_key - x_key)}；仅 XMLTV 有：{len(x_key - epg_key)}")
        only_x = sorted(x_norm[k] for k in (x_key - epg_key) if k in x_norm)
        if only_x:
            add("\n**仅 XMLTV 有、官方 EPG 无**：\n")
            add("> " + "、".join(only_x[:80]) + ("…" if len(only_x) > 80 else ""))
        add("")

    text = "\n".join(lines)
    print(f"epg_channels={len(epg_channels)} with_programs={len(withp)} playlist={len(playlist)} "
          f"hit={len(hit)} empty={len(hit_empty)} miss={len(miss)}")
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"报告: {args.report}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

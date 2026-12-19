#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对比“抓包得到的官方频道表”与“现有播放列表”(txt 或 m3u)，输出差异报告。

用法：
  python3 scripts/report/diff-channels.py --captured capture/channels/channels.json \
      --playlist /path/to/dx.txt --report capture/report/channels-diff.md
  python3 scripts/report/diff-channels.py --captured capture/channels/channels.json \
      --playlist /path/to/dx.m3u

输入：
  --captured  parse-channel-list.py 生成的 channels.json（含 pip / multicast / timeshift 字段）
  --playlist  现有成品：txt（`名称,rtp://...` 与 `分组,#genre#`）或 m3u（#EXTINF 行 + 下一行 URL）
输出：
  终端摘要；可选 --report 写 Markdown 报告（含“抓取表独有/列表独有/画中画/回看交叉”）

口径说明：
  * 按组播地址比对（去掉 rtp:// 与 igmp:// 前缀、去查询串、小写）；
  * “抓取表独有”仅统计常规频道（去掉画中画）；画中画条数单独列出；
  * 本脚本不内置任何频道名过滤名单：购物频道等是否“按约定不收录”由你自行判断并在报告中说明。"""
import argparse
import collections
import json
import os
import re
import sys

SKIP_EXTRA_KEYS = ("has_timeshift_url",)


def addr_key(u):
    m = re.match(r"(?:rtp|igmp|rtsp)://([0-9.]+):(\d+)", (u or "").strip())
    if u and u.strip().startswith("rtsp://"):
        return None
    return f"{m.group(1)}:{m.group(2)}" if m else None


def load_txt(path):
    """读取 txt 播放列表，返回 OrderedDict[addr_key] = name（保留首次顺序）。"""
    out = collections.OrderedDict()
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or "#genre#" in line or "," not in line:
                continue
            name, url = line.split(",", 1)
            k = addr_key(url)
            if k and k not in out:
                out[k] = name.strip()
    return out


def load_m3u(path):
    out = collections.OrderedDict()
    cur = None
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if line.startswith("#EXTINF"):
                cur = line.rsplit(",", 1)[-1].strip() if "," in line else line
            elif line and not line.startswith("#") and cur is not None:
                k = addr_key(line)
                if k and k not in out:
                    out[k] = cur
                cur = None
    return out


def load_playlist(path):
    if path.lower().endswith(".m3u") or path.lower().endswith(".m3u.txt") or path.lower().endswith(".m3u8"):
        return load_m3u(path)
    return load_txt(path)


def main(argv=None):
    ap = argparse.ArgumentParser(description="抓包频道表 vs 现有播放列表 差异报告")
    ap.add_argument("--captured", required=True, help="channels.json 路径")
    ap.add_argument("--playlist", required=True, help="现有 txt / m3u 播放列表路径")
    ap.add_argument("--report", default="", help="可选：输出 Markdown 报告路径")
    args = ap.parse_args(argv)

    for p in (args.captured, args.playlist):
        if not os.path.isfile(p):
            raise SystemExit(f"[diff-channels] 找不到文件: {p}")
    chans = json.load(open(args.captured, encoding="utf-8"))
    pl = load_playlist(args.playlist)

    main_ch = [c for c in chans if not c.get("pip")]
    pip_ch = [c for c in chans if c.get("pip")]
    cap_by_key = collections.OrderedDict()
    for c in main_ch:
        k = addr_key(c.get("multicast"))
        if k and k not in cap_by_key:
            cap_by_key[k] = c

    overlap = sorted(set(cap_by_key) & set(pl), key=lambda x: tuple(map(int, x.replace(":", ".").split("."))))
    only_cap = [k for k in cap_by_key if k not in pl]
    only_pl = [k for k in pl if k not in cap_by_key]

    lines = []
    add = lines.append
    add(f"# 频道表差异报告\n")
    add(f"- 抓取表：{len(chans)} 条（常规 {len(main_ch)} / 画中画 {len(pip_ch)}）")
    add(f"- 现有列表：{len(pl)} 个频道地址")
    add(f"- 按组播地址比对：重合 {len(overlap)}；抓取表独有 {len(only_cap)}；现有列表独有 {len(only_pl)}；"
        f"画中画 {len(pip_ch)} 条（默认不纳入比较）\n")

    def addr_sort(k):
        try:
            return tuple(map(int, k.replace(":", ".").split(".")))
        except Exception:
            return (0, 0, 0, 0, 0)

    add("## 抓取表有、现有列表没有（常规频道）\n")
    if only_cap:
        add("| 频道号 | 名称 | 组播地址 | 回看标记 | 画中画 | 分组 |")
        add("|---|---|---|---|---|---|")
        for k in sorted(only_cap, key=addr_sort):
            c = cap_by_key[k]
            add(f"| {c.get('number','')} | {c.get('name','')} | {c.get('multicast') or '-'} "
                f"| {'是' if c.get('timeshift') else '否'} | {'是' if c.get('pip') else '否'} | {c.get('group','')} |")
    else:
        add("（无）")
    add("")

    add("## 现有列表有、抓取表没有\n")
    if only_pl:
        add("| 组播地址 | 名称 |")
        add("|---|---|")
        for k in sorted(only_pl, key=addr_sort):
            add(f"| {k} | {pl[k]} |")
    else:
        add("（无）")
    add("")

    add("## 回看标记交叉\n")
    ts1 = [c for c in main_ch if c.get("timeshift") and addr_key(c.get("multicast")) in pl]
    ts1_no_pl = [c for c in main_ch if c.get("timeshift") and addr_key(c.get("multicast")) not in pl]
    add(f"- 抓取表标 `timeshift=true` 的常规频道共 {sum(1 for c in main_ch if c.get('timeshift'))} 条；"
        f"其中在现有列表里 {len(ts1)} 条，不在的 {len(ts1_no_pl)} 条"
        + (f"：{', '.join(c['name'] for c in ts1_no_pl[:10])}" if ts1_no_pl else ""))
    add(f"- 抓取表无 `timeshift` 标记但在现有列表里的地址：{sum(1 for c in main_ch if not c.get('timeshift') and addr_key(c.get('multicast')) in pl)} 条")
    add("")

    text = "\n".join(lines)
    print(f"captured={len(chans)} main={len(main_ch)} pip={len(pip_ch)} playlist={len(pl)} "
          f"overlap={len(overlap)} only_captured={len(only_cap)} only_playlist={len(only_pl)}")
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        open(args.report, "w", encoding="utf-8").write(text)
        print(f"报告: {args.report}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把机顶盒频道列表页面（getchannellistHWCTC.jsp 的响应）解析成结构化 JSON + 播放列表。

输入是 HTML/JS 文本：每条频道是一行
    Authentication.CTCSetConfig('Channel','ChannelID="..." ... ChannelURL="igmp://..." ...');
本脚本用正则抽出属性，不依赖浏览器/DOM。

用法：
  python3 scripts/iptv/parse-channel-list.py capture/raw/channels.html --out capture/channels
  python3 scripts/iptv/parse-channel-list.py channels.html --out capture/channels \
      --local-keywords "省名,省会名" --local-group 本地

输出（--out 目录）：
  channels.json         脱敏后的结构化频道表（不含 TimeShiftURL 等带会话令牌的字段）
  channels-all.m3u      全量（含“画中画”频道）
  channels-main.m3u     仅常规频道（去掉“画中画”）
  channels-main.txt     常规频道，按 #genre# 分组（与常见 txt 播放列表同格式）

注意：
  * 输出已去掉带令牌的 URL（只保留 multicast 与 timeshift 布尔标记）；
  * 分组关键词只是展示用，按你的频道命名习惯用 --local-keywords 调整即可。

退出码：0 成功 / 1 输入文件或解析失败 / 2 参数错误。"""
import argparse
import collections
import json
import os
import re
import sys

GROUP_ORDER = ["央视", "4K", "卫视", "本地", "专区", "其他"]
PIP_MARK = "画中画"
# 捕获用 [^'] 而非 .*?（Kimi R4-P2-5）：re.S 下 .*? 遇到缺 `');` 结尾的截断记录会把
# 后面所有正常频道吞进自己肚子里（实测两条变一条、甲台静默消失）；[^'] 在下一条
# 记录的字符串定界符处自然停下，截断只损失当条
CHANNEL_RE = re.compile(r"CTCSetConfig\('Channel','([^']*)'\);", re.S)
ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


def parse_channels(html):
    """从频道列表 HTML 中抽出每条频道的原始属性 dict（保持原始顺序）。"""
    return [dict(ATTR_RE.findall(m.group(1).strip())) for m in CHANNEL_RE.finditer(html or "")]


def _int_or(v, default=0):
    """字段转 int，脏数据（"abc" 等）返回默认值而不是抛异常毁掉整张表
    （TimeShiftLength 等元字段出错不应让 run-daily 的 parse 阶段全表失败）。"""
    try:
        return int(str(v).strip() or 0)
    except (TypeError, ValueError):
        return default


def multicast_of(url):
    """把 igmp://x:port 或 rtp://x:port 统一成 rtp://x:port；非组播地址返回 None。

    正则锚定到结尾（Kimi R4-P2-5）：不锚定会从 igmp://8.8.8.8:5140xyz 里提取出
    8.8.8.8:5140——地址被截断污染却不报错；build 层 is_multicast_addr 仍会兜底。
    IP 部分收紧为点分四段（R5-P3-12）：[0-9.]+ 会放过 1.2.3 这类残缺形态。"""
    m = re.match(r"(?:igmp|rtp)://([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+):([0-9]+)$",
                 (url or "").strip())
    return f"rtp://{m.group(1)}:{m.group(2)}" if m else None


def group_of(name, local_keywords=(), local_group="本地"):
    if PIP_MARK in name:
        return PIP_MARK
    up = name.upper()
    if "CCTV" in up or "CGTN" in up:
        return "央视"
    if "4K" in up:
        return "4K"
    if "卫视" in name:
        return "卫视"
    if any(k and k in name for k in local_keywords):
        return local_group
    if "专区" in name:
        return "专区"
    return "其他"


def sanitize(raw, local_keywords=(), local_group="本地"):
    """原始属性 → 结构化记录（去掉一切带会话令牌的字段）。"""
    chans = []
    for c in raw:
        name = c.get("ChannelName", "")
        mc = multicast_of(c.get("ChannelURL"))
        chans.append({
            "number": c.get("UserChannelID", ""),
            "name": name,
            "channel_id": c.get("ChannelID", ""),
            "multicast": mc,
            "is_hd": c.get("IsHDChannel") == "2",
            "timeshift": c.get("TimeShift") == "1",
            "timeshift_len": _int_or(c.get("TimeShiftLength")),
            "has_timeshift_url": bool(c.get("TimeShiftURL")),
            "pip": PIP_MARK in name,
            "group": group_of(name, local_keywords, local_group),
        })
    return chans


def stats_of(chans):
    main = [c for c in chans if not c["pip"]]
    groups = collections.Counter(c["group"] for c in main)
    return {
        "total": len(chans),
        "main": len(main),
        "pip": len(chans) - len(main),
        "with_multicast": sum(1 for c in chans if c["multicast"]),
        "no_multicast": [c["name"] for c in chans if not c["multicast"]],
        "timeshift_main": sum(1 for c in main if c["timeshift"]),
        "groups": {g: groups[g] for g in GROUP_ORDER if groups.get(g)},
    }


def write_outputs(chans, out_dir, local_group="本地", prefix="channels"):
    os.makedirs(out_dir, exist_ok=True)
    main = [c for c in chans if not c["pip"]]

    with open(os.path.join(out_dir, f"{prefix}.json"), "w", encoding="utf-8") as f:
        json.dump(chans, f, ensure_ascii=False, indent=1)

    def write_m3u(path, items):
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write("#EXTM3U\n")
            for c in items:
                if not c["multicast"]:
                    continue
                name = c["name"].replace('"', "&quot;")
                group = c["group"].replace('"', "&quot;")
                f.write(f'#EXTINF:-1 tvg-name="{name}" group-title="{group}",{c["name"]}\n')
                f.write(c["multicast"] + "\n")

    write_m3u(os.path.join(out_dir, f"{prefix}-all.m3u"), chans)
    write_m3u(os.path.join(out_dir, f"{prefix}-main.m3u"), main)

    order = [g for g in GROUP_ORDER if g != local_group]
    bygrp = collections.OrderedDict((g, []) for g in order)
    bygrp[local_group] = []
    for c in main:
        bygrp.setdefault(c["group"], []).append(c)
    with open(os.path.join(out_dir, f"{prefix}-main.txt"), "w", encoding="utf-8", newline="\n") as f:
        for g, items in bygrp.items():
            if not items:
                continue
            f.write(f"{g},#genre#\n")
            for c in items:
                if c["multicast"]:
                    f.write(f'{c["name"]},{c["multicast"]}\n')
    return stats_of(chans)


def main(argv=None):
    ap = argparse.ArgumentParser(description="频道列表 HTML -> JSON / m3u / txt")
    ap.add_argument("html", help="频道列表页面文件（getchannellistHWCTC 的响应正文）")
    ap.add_argument("--out", default="capture/channels", help="输出目录（默认 capture/channels）")
    ap.add_argument("--local-keywords", default="", help="本地台关键词，逗号分隔（例如 省名,省会名）")
    ap.add_argument("--local-group", default="本地", help="本地台分组名（默认 本地）")
    args = ap.parse_args(argv)

    if not os.path.isfile(args.html):
        raise SystemExit(f"[parse-channel-list] 找不到文件: {args.html}")
    with open(args.html, encoding="utf-8", errors="replace") as f:
        html = f.read()
    raw = parse_channels(html)
    if not raw:
        print("[parse-channel-list] 未解析到任何 CTCSetConfig('Channel', ...) 记录；"
              "请确认输入是 getchannellistHWCTC.jsp 的响应、且不是 resignon 登录页。", file=sys.stderr)
        return 1
    kws = tuple(k.strip() for k in args.local_keywords.split(",") if k.strip())
    chans = sanitize(raw, kws, args.local_group)
    st = write_outputs(chans, args.out, args.local_group)
    print(f"total={st['total']} main={st['main']} pip={st['pip']} "
          f"multicast={st['with_multicast']} timeshift_main={st['timeshift_main']}")
    print("groups(main): " + ", ".join(f"{k}={v}" for k, v in st["groups"].items()))
    if st["no_multicast"]:
        print("no-multicast: " + ", ".join(st["no_multicast"][:10]))
    print(f"输出目录: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

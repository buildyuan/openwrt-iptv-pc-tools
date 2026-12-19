#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把抓取到的频道表（parse-channel-list.py 的 channels.json）按清洗规则生成 dx.txt / dx.m3u。

清洗规则不写在代码里，全部来自本地 rules JSON（模板见 config/playlist-rules.example.json，
真实规则文件已被 .gitignore 忽略）。不传 --rules 时按“原样”输出（仅按 group 分组、跳过画中画）。

用法：
  python3 scripts/iptv/build-playlist.py --channels capture/channels/channels.json \
      --rules config/playlist-rules.json --out-dir capture/playlist
  python3 scripts/iptv/build-playlist.py --channels capture/channels/channels.json \
      --rules config/playlist-rules.json --out-dir capture/playlist --basename dx

规则字段（全部可选）：
  drop_names         [str]        按频道名忽略（如购物频道），只按名字不按地址
  drop_groups        [str]        整组忽略
  group_rename       {旧: 新}      分组更名
  group_order        [str]        输出分组顺序（未列出的分组按出现顺序排在后面）
  rename             {旧: 新}      频道改名
  address_names      {地址: 名称}   按组播地址固定频道名（地址稳定、名称易变）
  merge_4k           {主频道: 4K频道} 把 4K 频道地址并入主频道开头，并移除 4K 条目
  extra_backup       {频道名: 地址}  追加备用源，插到地址表第 2 位（已存在则跳过）
  tvg_aliases        {显示名: EPG名} m3u 的 tvg-name 与行尾显示名分离（给 EPG 匹配用）
  replay_overrides   {频道名: rtsp URL} 按频道指定回看源（对全部地址生效）
  replay_by_address  {地址: rtsp URL}   按组播地址指定回看源
  epg_url            str          非空则 m3u 头部写 #EXTM3U x-tvg-url="..."
  catchup_template   str          回看属性模板（必须含 {url} 占位）
  keep_pip           bool         是否保留“画中画”频道（默认 false）

处理顺序：
  1. 读 channels.json，跳过画中画（默认）与无组播地址的条目，按 group 分组并保持输入顺序；
  2. address_names：按地址钉死频道名；
  3. rename：按名称改名（先归一名字，后面的规则都按最终名写）；
  4. merge_4k：按最终名把 4K 频道地址前置合并到主频道，4K 条目清空；
  5. 同组同名合并：保留首次出现位置，地址去重追加；
  6. extra_backup：备用源插到第 2 位；
  7. drop_names / drop_groups 过滤，group_rename 合并分组，按 group_order 排序；
  8. 写 dx.txt（`分组,#genre#` + `名称,地址`，CRLF）；
  9. 以 dx.txt 的频道/地址/顺序为准重建 dx.m3u（CRLF，带可选 catchup-source 回看模板）。

回看 URL 的选择顺序：replay_overrides[频道名] → replay_by_address[当前地址] →
同频道其它地址的 replay_by_address（兜底）；都没有则该条不写 catchup 属性。

退出码：0 成功 / 1 输入数据错误 / 2 参数或规则错误

注意：
  * 本脚本不内置任何真实频道名、组播地址、回看 URL；请写进本地 rules 文件且不要提交；
  * rules 里的地址可写 `rtp://239.x.x.x:port` 或省略前缀 `239.x.x.x:port`，两者等价；
  * 输出为运行时产物（默认 capture/playlist/），不入库。"""
import argparse
import collections
import json
import os
import re
import sys

DEFAULT_CATCHUP = (
    ' catchup="default" catchup-source="'
    '{url}?playseek=${(b)yyyyMMddHHmmss}-${(e)yyyyMMddHHmmss}"'
)
PIP_MARK = "画中画"
KNOWN_RULES = {
    "drop_names", "drop_groups", "group_rename", "group_order", "rename",
    "address_names", "merge_4k", "extra_backup", "tvg_aliases",
    "replay_overrides", "replay_by_address", "epg_url", "catchup_template",
    "keep_pip",
}


def die(msg, code):
    print(f"[ERROR] {msg}", file=sys.stderr)
    raise SystemExit(code)


def key(addr):
    """地址归一：去掉 rtp:// 前缀与空白，用于比较/匹配。"""
    return re.sub(r"^rtp://", "", (addr or "").strip(), flags=re.I)


def full_addr(addr):
    """规则里的地址补全为 rtp://形式；非 IP:端口 形态返回 None。"""
    a = (addr or "").strip()
    if not a:
        return None
    if re.match(r"^rtp://\d+\.\d+\.\d+\.\d+:\d+$", a, flags=re.I):
        return "rtp://" + a[6:]
    if re.match(r"^\d+\.\d+\.\d+\.\d+:\d+$", a):
        return "rtp://" + a
    return None


def load_rules(path):
    if not path:
        return {}
    if not os.path.exists(path):
        die(f"找不到规则文件: {path}", 2)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        die(f"规则文件解析失败: {path}: {e}", 2)
    if not isinstance(data, dict):
        die("规则文件顶层必须是 JSON 对象", 2)
    unknown = sorted(set(data) - KNOWN_RULES)
    if unknown:
        print(f"[WARN] 忽略未知规则字段: {', '.join(unknown)}", file=sys.stderr)
    return data


def load_channels(path):
    if not os.path.exists(path):
        die(f"找不到频道表文件: {path}", 1)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        die(f"频道表解析失败: {path}: {e}", 1)
    if not isinstance(data, list):
        die("频道表顶层必须是 JSON 数组（parse-channel-list.py 的 channels.json）", 1)
    return [c for c in data if isinstance(c, dict)]


def add_unique(addrs, addr):
    if key(addr) not in {key(a) for a in addrs}:
        addrs.append(addr)


def build_groups(chans, include_pip, log):
    """输入频道数组 -> OrderedDict{group: [[name, [addr]], ...]}；跳过画中画/无组播。"""
    groups = collections.OrderedDict()
    skipped = collections.Counter()
    for c in chans:
        name = (c.get("name") or "").strip()
        if not name:
            skipped["empty"] += 1
            continue
        if (c.get("pip") or PIP_MARK in name) and not include_pip:
            skipped["pip"] += 1
            continue
        addr = full_addr(c.get("multicast"))
        if not addr:
            skipped["no_multicast"] += 1
            continue
        g = (c.get("group") or "其他").strip() or "其他"
        blocks = groups.setdefault(g, [])
        block = next((b for b in blocks if b[0] == name), None)
        if block is None:
            blocks.append([name, [addr]])
        else:
            add_unique(block[1], addr)
    if skipped:
        log.append(
            "skip: " + ", ".join(f"{k}={v}" for k, v in sorted(skipped.items()))
        )
    return groups


def merge_4k(groups, mapping, log):
    if not mapping:
        return
    idx = {}
    for blocks in groups.values():
        for b in blocks:
            idx.setdefault(b[0], b)
    for base, k4 in mapping.items():
        if base not in idx or k4 not in idx:
            continue
        bb, kb = idx[base], idx[k4]
        if bb is kb:
            continue
        moved = [a for a in kb[1]]
        bb[1] = moved + [a for a in bb[1] if key(a) not in {key(x) for x in moved}]
        kb[1] = []
        log.append(f"merge-4k: {k4} -> {base} ({len(bb[1])} addrs)")


def pin_by_addr(groups, mapping, log):
    if not mapping:
        return
    amap = {}
    for k, v in mapping.items():
        if v:
            amap[key(k)] = v
    for g, blocks in groups.items():
        for b in blocks:
            names = {amap[key(a)] for a in b[1] if key(a) in amap}
            if len(names) > 1:
                print(
                    f"[WARN] 频道 {b[0]} 含多个不同 address_names 结果: {sorted(names)}",
                    file=sys.stderr,
                )
            elif names:
                new = names.pop()
                if new != b[0]:
                    log.append(f"pin-name: [{g}] {b[0]} -> {new}")
                    b[0] = new


def rename_blocks(groups, mapping, log):
    if not mapping:
        return
    for g, blocks in groups.items():
        for b in blocks:
            new = mapping.get(b[0])
            if new and new != b[0]:
                log.append(f"rename: [{g}] {b[0]} -> {new}")
                b[0] = new


def merge_same_name(groups, log):
    for g, blocks in groups.items():
        seen, out = {}, []
        for b in blocks:
            dst = seen.get(b[0])
            if dst is None:
                seen[b[0]] = b
                out.append(b)
                continue
            before = len(dst[1])
            for a in b[1]:
                add_unique(dst[1], a)
            log.append(
                f"merge-same: [{g}] {b[0]} +{len(dst[1]) - before} addrs"
            )
        groups[g] = out


def add_extra_backup(groups, mapping, log):
    if not mapping:
        return
    for g, blocks in groups.items():
        for b in blocks:
            extra = full_addr(mapping.get(b[0]))
            if not extra:
                continue
            if key(extra) in {key(a) for a in b[1]}:
                log.append(f"backup: [{g}] {b[0]} already has {extra}")
                continue
            pos = 1 if len(b[1]) > 1 else len(b[1])
            b[1].insert(pos, extra)
            log.append(f"backup: [{g}] {b[0]} insert {extra} @{pos + 1}")


def finalize_groups(groups, rules, log):
    """过滤/分组更名/排序，返回 OrderedDict{最终分组: [[name, addrs], ...]}。"""
    drop_names = set(rules.get("drop_names") or [])
    drop_groups = set(rules.get("drop_groups") or [])
    group_rename = rules.get("group_rename") or {}
    out = collections.OrderedDict()
    dropped_ch = dropped_grp = 0
    for g, blocks in groups.items():
        if g in drop_groups:
            dropped_grp += sum(1 for b in blocks if b[1])
            continue
        kept = []
        for b in blocks:
            if not b[1]:
                continue
            if b[0] in drop_names:
                dropped_ch += 1
                continue
            kept.append(b)
        if not kept:
            continue
        gg = group_rename.get(g, g)
        out.setdefault(gg, []).extend(kept)
    if dropped_ch or dropped_grp:
        log.append(f"drop: channels={dropped_ch} group_channels={dropped_grp}")
    order = rules.get("group_order") or []
    if order:
        rank = {g: i for i, g in enumerate(order)}
        ordered = collections.OrderedDict()
        for g in sorted(out, key=lambda x: rank.get(x, len(order))):
            ordered[g] = out[g]
        out = ordered
    return out


def write_txt(path, out_groups):
    lines, n_ch, n_addr = [], 0, 0
    for g, blocks in out_groups.items():
        if not blocks:
            continue
        lines.append(f"{g},#genre#")
        for name, addrs in blocks:
            for a in addrs:
                lines.append(f"{name},{a}")
                n_addr += 1
            n_ch += 1
    with open(path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("\n".join(lines))
    return n_ch, n_addr


def write_m3u(path, out_groups, rules, epg_url):
    header = f'#EXTM3U x-tvg-url="{epg_url}"' if epg_url else "#EXTM3U"
    catchup_tpl = rules.get("catchup_template") or DEFAULT_CATCHUP
    replay_over = rules.get("replay_overrides") or {}
    replay_addr = {
        key(k): v for k, v in (rules.get("replay_by_address") or {}).items() if v
    }
    tvg_aliases = rules.get("tvg_aliases") or {}
    lines = [header]
    n_ch = n_addr = n_catchup = 0
    for g, blocks in out_groups.items():
        for name, addrs in blocks:
            tvg = tvg_aliases.get(name) or name
            fallback = next(
                (replay_addr[key(a)] for a in addrs if key(a) in replay_addr), None
            )
            for a in addrs:
                smil = replay_over.get(name) or replay_addr.get(key(a)) or fallback
                attr = catchup_tpl.replace("{url}", smil) if smil else ""
                if smil:
                    n_catchup += 1
                lines.append(
                    f'#EXTINF:-1 tvg-name="{tvg}" group-title="{g}"{attr},{name}'
                )
                lines.append(a)
                n_addr += 1
            n_ch += 1
    with open(path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("\n".join(lines) + "\n")
    return n_ch, n_addr, n_catchup


def main():
    ap = argparse.ArgumentParser(
        description="把抓取到的频道表清洗成 dx.txt / dx.m3u（规则来自本地 JSON）"
    )
    ap.add_argument("--channels", required=True, help="parse-channel-list.py 生成的 channels.json")
    ap.add_argument("--rules", default=None, help="清洗规则 JSON（模板 config/playlist-rules.example.json）")
    ap.add_argument("--out-dir", default="capture/playlist", help="输出目录（默认 capture/playlist）")
    ap.add_argument("--basename", default="dx", help="输出文件名前缀（默认 dx → dx.txt / dx.m3u）")
    ap.add_argument("--epg-url", default=None, help="写入 m3u 头部的 x-tvg-url（覆盖 rules.epg_url）")
    ap.add_argument("--include-pip", action="store_true", help="保留“画中画”频道（默认跳过）")
    args = ap.parse_args()

    rules = load_rules(args.rules)
    chans = load_channels(args.channels)
    include_pip = bool(args.include_pip or rules.get("keep_pip"))
    epg_url = args.epg_url if args.epg_url is not None else (rules.get("epg_url") or "")

    log = []
    groups = build_groups(chans, include_pip, log)
    pin_by_addr(groups, rules.get("address_names") or {}, log)
    rename_blocks(groups, rules.get("rename") or {}, log)
    merge_4k(groups, rules.get("merge_4k") or {}, log)
    merge_same_name(groups, log)
    add_extra_backup(groups, rules.get("extra_backup") or {}, log)
    out_groups = finalize_groups(groups, rules, log)

    os.makedirs(args.out_dir, exist_ok=True)
    txt_path = os.path.join(args.out_dir, args.basename + ".txt")
    m3u_path = os.path.join(args.out_dir, args.basename + ".m3u")
    n_ch, n_addr = write_txt(txt_path, out_groups)
    m_ch, m_addr, n_catchup = write_m3u(m3u_path, out_groups, rules, epg_url)

    for line in log:
        print("  " + line)
    print(f"CHANNELS={n_ch} ADDRS={n_addr} GROUPS={len(out_groups)}")
    print(f"TXT_OK {txt_path}")
    print(f"M3U_OK {m3u_path} channels={m_ch} addrs={m_addr} catchup={n_catchup}")
    print("DONE")


if __name__ == "__main__":
    main()

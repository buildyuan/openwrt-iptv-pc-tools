#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把抓取到的频道表（parse-channel-list.py 的 channels.json）按清洗规则生成 dx.txt / dx.m3u / fcc.m3u。

清洗规则不写在代码里，全部来自本地 rules JSON（模板见 config/playlist-rules.example.json，
真实规则文件已被 .gitignore 忽略）。不传 --rules 时按“原样”输出（仅按 group 分组、跳过画中画）。

用法：
  python3 scripts/iptv/build-playlist.py --channels capture/channels/channels.json \
      --rules config/playlist-rules.json --out-dir capture/playlist
  python3 scripts/iptv/build-playlist.py --channels capture/channels/channels.json \
      --rules config/playlist-rules.json --out-dir capture/playlist --basename dx

基线增量模式（方案 B，推荐用于定时更新已有播放列表）：
  python3 scripts/iptv/build-playlist.py --channels capture/channels/channels.json \
      --rules config/playlist-rules.json --baseline-dir <含 dx.txt/dx.m3u 的目录> --out-dir capture/playlist
  # 离线复用本地 EPG / 台标清单（在线时默认从 rules.epg_url / rules.logo_index_url 拉取）：
  python3 scripts/iptv/build-playlist.py --channels capture/channels/channels.json \
      --rules config/playlist-rules.json --baseline-dir base --out-dir out \
      --epg-file epg.gz --logo-index-file logo-tree.json

  以 --baseline-dir 下的 dx.txt/dx.m3u 为基线：清洗抓取表得到的同名频道只做增量补充
  （基线已有地址与顺序全部保留，抓取表中新出现的地址按 extra_backup 规则插第 2 位否则追加）；
  基线里有而抓取表没有的频道原样保留（如本地台/第三方源）；抓取表中的新官方频道追加到对应分组。
  m3u 沿用基线每个频道/地址的 catchup-source 与 tvg-name，新地址回退到同频道已有回看源。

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
  epg_lookup         bool         是否按 EPG 生成 tvg-id/tvg-logo（默认 true；无 epg_url/--epg-file 时跳过）
  epg_aliases        {显示名或tvg-name: EPG id或display-name} 仅用于 EPG 匹配，不改写 tvg-name
  logo_provider      str          台标 URL 模板，支持 {name}/{name|uppercase}/{name|lowercase}（值会 URL 编码）
  logo_index_url     str          可选台标清单 JSON（Gitee git tree 或 ["X.png", ...]），用于只写存在的台标
  logo_names         {显示名或tvg-name: 台标名} 指定 logo_provider 使用的台标名
  catchup_template   str          回看属性模板（必须含 {url} 占位）
  （m3u_addr_template 已废弃，2027-01-01 起 dx.m3u 固定直出 rtp:// 组播 + rtsp 回看，
   兼容内网直接播放；规则里配置非空值会直接报错，如需单播请改用 fcc_m3u_addr_template；
   dx.txt 始终输出 rtp:// 组播地址作为兜底）
  fcc_m3u_addr_template str       仅 fcc.m3u 地址行模板（rtp2httpd+FCC 单播：
                                  http://<ROUTER_LAN_IP>:5140/rtp/{addr}?fcc=<FCC_IP>:8027&fcc-type=huawei）；
                                  配置后额外输出 fcc.m3u（频道/元数据/回看与 dx.m3u 完全一致，
                                  仅地址行换成 FCC 单播，供播放器快速换台），留空则不生成
  keep_pip           bool         是否保留“画中画”频道（默认 false）
  baseline_group_map {抓取分组: 基线分组} 基线模式下新增官方频道的分组映射

处理顺序：
  1. 读 channels.json，跳过画中画（默认）与无组播地址的条目，按 group 分组并保持输入顺序；
  2. address_names：按地址钉死频道名；
  3. rename：按名称改名（先归一名字，后面的规则都按最终名写）；
  4. merge_4k：按最终名把 4K 频道地址前置合并到主频道，4K 条目清空；
  5. 同组同名合并：保留首次出现位置，地址去重追加；
  6. extra_backup：备用源插到第 2 位；
  7. drop_names / drop_groups 过滤，group_rename 合并分组，按 group_order 排序；
  8. 写 dx.txt（`分组,#genre#` + `名称,地址`，LF）；
  9. 以 dx.txt 的频道/地址/顺序为准重建 dx.m3u（LF，带可选 tvg-id/tvg-logo 与 catchup-source 回看模板）。
     tvg-id 来自 EPG 精确匹配（epg_aliases 仅作补充）；tvg-logo 优先 EPG icon，其次 logo_provider
     按候选名渲染，配置 logo_index_url/--logo-index-file 时只写清单中存在的台标；无回看地址的频道
     不写任何 catchup 属性（不写空 catchup="" / catchup-source=""）；
  10. 配置 fcc_m3u_addr_template 时以相同内容额外生成 fcc.m3u（地址行换成 rtp2httpd+FCC 单播）。

回看 URL 的选择顺序：replay_overrides[频道名] → replay_by_address[当前地址] →
同频道其它地址的 replay_by_address（兜底）；都没有则该条不写 catchup 属性。

退出码：0 成功 / 1 输入数据错误 / 2 参数或规则错误

注意：
  * 本脚本不内置任何真实频道名、组播地址、回看 URL；请写进本地 rules 文件且不要提交；
  * rules 里的地址可写 `rtp://239.x.x.x:port` 或省略前缀 `239.x.x.x:port`，两者等价；
  * 输出契约：全部地址必须是 rtp://IP:端口 组播（输出前全量断言）；基线 dx.txt 含非法地址行
    会直接报错指名（不再静默丢弃后让安全闸报"数量缩减"）；
  * 未配置 fcc_m3u_addr_template 时会删除 out-dir 里的残留旧 fcc 产物（防误当最新文件）；
  * 输出为运行时产物（默认 capture/playlist/），不入库。"""
import argparse
import collections
import gzip
import io
import ipaddress
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

DEFAULT_CATCHUP = (
    ' catchup="default" catchup-source="'
    '{url}?playseek=${(b)yyyyMMddHHmmss}-${(e)yyyyMMddHHmmss}"'
)
PIP_MARK = "画中画"
KNOWN_RULES = {
    "drop_names", "drop_groups", "group_rename", "group_order", "rename",
    "address_names", "merge_4k", "extra_backup", "tvg_aliases",
    "replay_overrides", "replay_by_address", "epg_url", "catchup_template",
    "m3u_addr_template", "fcc_m3u_addr_template", "keep_pip", "baseline_group_map",
    "epg_lookup", "epg_aliases",
    "logo_provider", "logo_index_url", "logo_names",
}

HTTP_TIMEOUT = 15
MAX_FETCH_BYTES = 64 * 1024 * 1024


def die(msg, code):
    print(f"[ERROR] {msg}", file=sys.stderr)
    raise SystemExit(code)


def key(addr):
    """地址归一：rtp:// 去前缀；rtp2httpd 单播地址还原为 IP:端口，用于比较/匹配。
    （udpxy 已弃用，其 /udp/ 路径形态不在此识别范围）"""
    a = (addr or "").strip().lstrip("\ufeff")
    m = re.match(r"^https?://[^/]+/rtp/([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+:[0-9]+)", a, re.I)
    if m:
        return m.group(1)
    return re.sub(r"^rtp://", "", a, flags=re.I)


def m3u_addr(addr, template):
    """按模板把 rtp:// 组播地址转为单播地址；非组播或模板为空时原样返回。"""
    tpl = (template or "").strip()
    a = (addr or "").strip()
    if not tpl or not is_multicast_addr(a):
        return a
    return tpl.replace("{addr}", a[6:])


def is_multicast_addr(addr):
    """严格校验 rtp://（或裸）IPv4 组播地址：点分四段数值合法 + 组播段(224-239) + 端口 1-65535；
    IP 段与端口均不接受前导零（:05140 / 239.049.x.x 有渲染歧义，拒绝以保证校验与输出字节一致）。

    full_addr / m3u_addr / 输出断言共用。此前用宽松正则 ^\\d+\\.\\d+\\.\\d+\\.\\d+:\\d+$，
    会放过 999.999.999.999:99999、公网单播 1.2.3.4:5140 等畸形/异类地址。
    （与 PC 工作区 epg/common.py 的同名函数同口径，DeepSeek 二轮 P2-1/P3-5；
    正则用 [0-9] 不用 \\d——Python 的 \\d 默认匹配全角/阿拉伯文等 Unicode 数字，
    int() 同样接受，会把非 ASCII 数字的地址放行进播放列表。R3-1）"""
    a = re.sub(r"^rtp://", "", (addr or "").strip(), flags=re.I)
    m = re.match(r"^([0-9]+)\.([0-9]+)\.([0-9]+)\.([0-9]+):([0-9]+)$", a)
    if not m:
        return False
    if any(g != "0" and g.startswith("0") for g in m.groups()):
        return False
    port = int(m.group(5))
    try:
        return ipaddress.IPv4Address(".".join(m.groups()[:4])).is_multicast and 1 <= port <= 65535
    except ipaddress.AddressValueError:
        return False


def full_addr(addr):
    """规则里的地址补全为 rtp://形式；非组播 IPv4:端口 形态返回 None。"""
    a = (addr or "").strip()
    if not a:
        return None
    if is_multicast_addr(a):
        return "rtp://" + re.sub(r"^rtp://", "", a, flags=re.I)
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
    # m3u_addr_template 已废弃（dx.m3u 固定 rtp:// 组播）：配置非空值直接报错，
    # 防止 dx.m3u 被误配成与 fcc.m3u 同构的单播、绕过一致性守卫
    if (data.get("m3u_addr_template") or "").strip():
        die("规则 m3u_addr_template 已废弃（dx.m3u 固定 rtp:// 组播）：请删除该键；"
            "如需单播/FCC 请改用 fcc_m3u_addr_template", 2)
    # fcc 模板校验：缺 {addr} 会把所有地址渲染成同一个 URL；缺 fcc= 则失去快速换台
    fcc_tpl_cfg = (data.get("fcc_m3u_addr_template") or "").strip()
    if fcc_tpl_cfg and "{addr}" not in fcc_tpl_cfg:
        die("规则 fcc_m3u_addr_template 缺少 {addr} 占位符", 2)
    if fcc_tpl_cfg and "fcc=" not in fcc_tpl_cfg:
        die("规则 fcc_m3u_addr_template 应包含 fcc= 参数（否则 fcc.m3u 无快速换台）", 2)
    # 回看模板校验：缺 {url} 时 catchup-source 无法拼出回看地址（与文档声明的"必须含 {url}"一致）
    catchup_tpl_cfg = (data.get("catchup_template") or "").strip()
    if catchup_tpl_cfg and "{url}" not in catchup_tpl_cfg:
        die("规则 catchup_template 缺少 {url} 占位符（回看地址无法拼接）", 2)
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
    """按地址钉频道名；同一原始频道名下若各地址映射到不同名称（如官方把两路分属两个频道），
    则按地址拆成多个频道块，保序输出。"""
    if not mapping:
        return
    amap = {}
    for k, v in mapping.items():
        if v:
            amap[key(k)] = v
    for g, blocks in groups.items():
        new_blocks = []
        for name, addrs in blocks:
            buckets = collections.OrderedDict()
            for a in addrs:
                nm = amap.get(key(a), name)
                buckets.setdefault(nm, []).append(a)
            for nm, aa in buckets.items():
                if nm != name:
                    log.append(f"pin-name: [{g}] {name} -> {nm} ({len(aa)} addrs)")
                new_blocks.append([nm, aa])
        groups[g] = new_blocks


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
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    return n_ch, n_addr


def check_output_contract(out_groups):
    """输出契约断言（写文件前调用）：全部地址为 rtp://组播IPv4:端口、无同名频道、无重复地址。

    full_addr 在抓取表与基线两处已把关，这里防御性兜底；同名/重复地址可能由
    group_rename 合并分组或基线合并引入（曾被实测复现），PC 端校验会因此失败而
    路由器守卫只看计数放行，统一在构建期 die 指名。地址查重是全局的——同组内
    两个不同频道复用同一地址与跨组重复同样拦截（与 update.validate 全局查重对称；
    现网基线 243 地址 0 重复；合法需求出现时再放宽为告警）。"""
    bad_addr = [(g, n, a) for g, blocks in out_groups.items()
                for n, aa in blocks for a in aa
                if not is_multicast_addr(a)]
    if bad_addr:
        g, n, a = bad_addr[0]
        die(f"输出含 {len(bad_addr)} 条非 rtp:// 组播地址（输出契约要求全部为 rtp://IP:端口），"
            f"首条: [{g}] {n} {a}", 1)
    name_owner = {}
    addr_owner = {}
    for g, blocks in out_groups.items():
        for n, aa in blocks:
            if n in name_owner:
                die(f"输出频道重名: [{name_owner[n]}] 与 [{g}] 均有「{n}」", 1)
            name_owner[n] = g
            for a in aa:
                ka = key(a)
                if ka in addr_owner:
                    og, on = addr_owner[ka]
                    die(f"输出地址重复: {a} 已被 [{og}]/「{on}」使用，现又出现在 [{g}]/「{n}」", 1)
                addr_owner[ka] = (g, n)


def parse_baseline_txt(path):
    """dx.txt -> OrderedDict{group: [[name, [addr]], ...]}（保持分组/频道/地址顺序）。

    基线里出现非 rtp://IP:端口（或裸 IP:端口）的地址行、无逗号畸形行、空名称行
    （,rtp://...）或空地址行（名称,）时直接报错并指名行内容——否则该行会被静默丢弃、
    输出比基线少一条，每日任务在 guard 报 "output shrank" 且不指名，排障困难
    （历史 dx.txt 曾混入外网 http 源）。
    """
    if not os.path.exists(path):
        die(f"找不到基线播放列表: {path}", 1)
    groups = collections.OrderedDict()
    cur = None
    bad = []
    for raw in open(path, encoding="utf-8"):
        line = raw.strip()
        if not line:
            continue
        if line.endswith(",#genre#"):
            cur = groups.setdefault(line[:-8], [])
            continue
        if "," not in line:
            # dx.txt 契约格式为 `分组,#genre#` / `名称,地址`；无逗号行必是畸形，报错而非静默跳过
            bad.append(line)
            continue
        name, addr = line.split(",", 1)
        name = name.strip()
        fa = full_addr(addr)
        if not name:
            # 空名称行（,rtp://...）与非法行同一口径：die 指名，不静默跳过
            bad.append(line)
            continue
        if fa is None:
            # 空地址字段（名称,）与非组播地址一律算非法——与"非法行 die"口径一致
            # （此前空地址静默跳过，会让输出比基线少一条且不指名，排障困难）
            bad.append(line)
            continue
        addr = fa
        if cur is None:
            cur = groups.setdefault("其他", [])
        block = next((b for b in cur if b[0] == name), None)
        if block is None:
            cur.append([name, [addr]])
        else:
            add_unique(block[1], addr)
    if bad:
        die(f"基线 {path} 含 {len(bad)} 条非法行（格式须为 `分组,#genre#` 或 `名称,rtp://组播IP:端口`；"
            f"无逗号行、空名称、空地址、非组播地址均算非法），请先人工清理基线，前 3 条: {bad[:3]}", 1)
    return groups


def parse_baseline_m3u(path):
    """解析基线 dx.m3u：header / tvg-name / tvg-id / tvg-logo / (显示名, 地址) -> 回看 smil URL。"""
    info = {"header": "#EXTM3U", "tvg": {}, "ids": {}, "logos": {}, "catchup": {}}
    if not os.path.exists(path):
        print(f"[WARN] 基线 m3u 不存在，跳过回看/tvg 继承: {path}", file=sys.stderr)
        return info
    lines = open(path, encoding="utf-8").read().splitlines()
    if lines and lines[0].strip().upper().startswith("#EXTM3U"):
        info["header"] = lines[0].strip()
    cur = None
    for line in lines:
        t = line.strip()
        if t.startswith("#EXTINF"):
            display = t.rsplit(",", 1)[-1].strip() if "," in t else ""
            if not display:
                continue
            m = re.search(r'tvg-name="([^"]*)"', t)
            info["tvg"][display] = m.group(1) if m else display
            m = re.search(r'tvg-id="([^"]*)"', t)
            if m and m.group(1).strip():
                info["ids"][display] = m.group(1).strip()
            m = re.search(r'tvg-logo="([^"]*)"', t)
            if m and m.group(1).strip():
                info["logos"][display] = m.group(1).strip()
            cm = re.search(r'catchup-source="([^"]*)"', t)
            smil = cm.group(1).split("?", 1)[0] if cm else ""
            cur = (display, smil)
        elif t and not t.startswith("#") and cur:
            display, smil = cur
            if smil:
                info["catchup"][(display, key(t))] = smil
            cur = None
    return info


def merge_with_baseline(base_groups, cap_groups, rules, log):
    """方案 B：用清洗后的抓取表增量更新基线（保留基线独有频道/分组/顺序）。"""
    cap_map = collections.OrderedDict()
    cap_group = {}
    for g, blocks in cap_groups.items():
        for name, addrs in blocks:
            if not addrs:
                continue
            cap_group.setdefault(name, g)
            cap_map.setdefault(name, [])
            for a in addrs:
                add_unique(cap_map[name], a)
    extra_map = {
        k: full_addr(v) for k, v in (rules.get("extra_backup") or {}).items() if full_addr(v)
    }
    group_map = rules.get("baseline_group_map") or {}
    merged = collections.OrderedDict()
    seen, kept_only, updated, added_ch = set(), 0, [], []
    kept_names = []
    for g, blocks in base_groups.items():
        out_blocks = []
        for name, addrs in blocks:
            seen.add(name)
            if name not in cap_map:
                out_blocks.append([name, list(addrs)])
                kept_only += 1
                kept_names.append(f"[{g}]{name}")
                continue
            # 基线地址全部保留（含基线独有的额外源）；只补充抓取表中新出现的官方地址
            kept = list(addrs)
            present = {key(a) for a in kept}
            extra = extra_map.get(name)
            added = []
            for a in cap_map[name]:
                if key(a) in present:
                    continue
                if extra and key(a) == key(extra):
                    pos = 1 if len(kept) > 1 else len(kept)
                    kept.insert(pos, a)
                else:
                    kept.append(a)
                present.add(key(a))
                added.append(a)
            if added:
                updated.append((g, name, added))
            out_blocks.append([name, kept])
        if out_blocks:
            merged[g] = out_blocks
    for name, addrs in cap_map.items():
        if name in seen or not addrs:
            continue
        cg = cap_group.get(name) or "其他"
        g = group_map.get(cg, cg)
        merged.setdefault(g, []).append([name, addrs])
        added_ch.append((g, name, len(addrs)))
    for g, name, added in updated:
        log.append(f"baseline-update: [{g}] {name} +{','.join(added)}")
    for g, name, n in added_ch:
        log.append(f"baseline-new: [{g}] {name} ({n} addrs)")
    log.append(
        f"baseline-merge: updated={len(updated)} added_channels={len(added_ch)} kept_only={kept_only}"
    )
    if kept_names:
        # 只打数量看不出混进坏台/旧名字，列名单便于审计（kept_only 是基线续命频道集合）
        log.append("baseline-kept-only: " + ",".join(kept_names))
    return merged


def reapply_drops(groups, rules, log):
    """基线合并后重跑 drop_names / drop_groups（Kimi R4-P1）。

    屏蔽规则只在 finalize_groups（合并前）生效；merge_with_baseline 会把"清洗后名单
    没有但基线 dx.txt 里有"的频道按 kept_only 原样复活——一旦被屏蔽频道（如购物台）
    进过一次基线，屏蔽就永久失效。合并后再兜一遍，保证屏蔽语义对基线频道同样成立。

    返回 (过滤后的分组, {"channels": n, "addrs": m})。run-daily 的 guard 用基线原始
    计数对产物做下界比较（R5-P1-1）：基线含被屏蔽频道时产物必然更少，必须扣掉本次
    合并后删除的数量，否则正确的屏蔽会被误判成 output shrank 而连续失败不推送。
    （由于 finalize_groups 已把 drop 频道从抓取表剔除，被删的只会是 kept_only 的
    基线频道本体，addr 计数与基线严格一致。）"""
    drop_names = set(rules.get("drop_names") or [])
    drop_groups = set(rules.get("drop_groups") or [])
    if not drop_names and not drop_groups:
        return groups, {"channels": 0, "addrs": 0}
    dropped_ch = dropped_addr = dropped_grp = 0
    dropped_names = []
    out = collections.OrderedDict()
    for g, blocks in groups.items():
        if g in drop_groups:
            dropped_grp += sum(1 for b in blocks if b[1])
            dropped_addr += sum(len(b[1]) for b in blocks if b[1])
            continue
        kept = [b for b in blocks if b[0] not in drop_names]
        if len(kept) != len(blocks):
            dropped_names.extend(b[0] for b in blocks if b[0] in drop_names)
            dropped_addr += sum(len(b[1]) for b in blocks if b[0] in drop_names)
        dropped_ch += len(blocks) - len(kept)
        if kept:
            out[g] = kept
    if dropped_ch or dropped_grp:
        msg = (f"drop-after-merge: channels={dropped_ch} addrs={dropped_addr} "
               f"group_channels={dropped_grp}")
        if dropped_names:
            # 只打数量看不出是哪些台被兜底删掉，列名单（前 10 个）便于审计
            shown = ",".join(dropped_names[:10]) + ("…" if len(dropped_names) > 10 else "")
            msg += f" names={shown}"
        log.append(msg)
    return out, {"channels": dropped_ch + dropped_grp, "addrs": dropped_addr}


def warn(msg):
    print(f"[WARN] {msg}", file=sys.stderr)


def attr_value(value):
    return str(value).replace('"', "&quot;")


def fetch_bytes(url):
    req = urllib.request.Request(url, headers={"User-Agent": "mytv-playlist-builder/1.0"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        data = resp.read(MAX_FETCH_BYTES + 1)
    if len(data) > MAX_FETCH_BYTES:
        raise ValueError("response too large")
    return data


def parse_epg_lookup(data):
    """XMLTV（XML 或 gzip）-> ({key_lower: {id, names, icon}}, 频道数)。

    流式扫描全文件，<programme> 解析完立即 clear()，只保留 <channel> 元数据，
    避免在低配路由器上把整份节目单树读进内存。
    """
    if data[:2] == b"\x1f\x8b":
        stream = gzip.GzipFile(fileobj=io.BytesIO(data))
    else:
        stream = io.BytesIO(data)
    lookup = {}
    count = 0
    try:
        for _event, elem in ET.iterparse(stream, events=("end",)):
            tag = elem.tag.rsplit("}", 1)[-1]
            if tag == "channel":
                cid = (elem.get("id") or "").strip()
                names, icon = [], ""
                for child in elem:
                    ctag = child.tag.rsplit("}", 1)[-1]
                    if ctag == "display-name":
                        text = (child.text or "").strip()
                        if text and text not in names:
                            names.append(text)
                    elif ctag in ("icon", "logo") and not icon:
                        src = (child.get("src") or "").strip()
                        if src:
                            icon = src
                if names:
                    rec = {"id": cid, "names": names, "icon": icon}
                    for k in [cid] + names:
                        if k:
                            lookup.setdefault(k.lower(), rec)
                    count += 1
                elem.clear()
            elif tag == "programme":
                elem.clear()
    finally:
        try:
            stream.close()
        except Exception:
            pass
    return lookup, count


def load_epg_lookup(epg_file, epg_url):
    try:
        if epg_file:
            with open(epg_file, "rb") as f:
                data = f.read()
        elif epg_url:
            data = fetch_bytes(epg_url)
        else:
            return None
        lookup, count = parse_epg_lookup(data)
        if not lookup:
            warn("EPG 中没有可用 <channel>，跳过 tvg-id/tvg-logo 生成")
            return None
        print(f"EPG_LOADED channels={count} keys={len(lookup)}")
        return lookup
    except Exception as e:
        warn(f"EPG 读取/解析失败，保留基线 tvg-id/tvg-logo: {e}")
        return None


def load_logo_index(index_file, index_url):
    """台标清单 -> 大写文件名集合（不含 .png）；支持 Gitee git tree JSON 或字符串/对象数组。"""
    try:
        if index_file:
            with open(index_file, encoding="utf-8") as f:
                data = json.load(f)
        elif index_url:
            data = json.loads(fetch_bytes(index_url).decode("utf-8"))
        else:
            return None
        items = []
        if isinstance(data, dict) and isinstance(data.get("tree"), list):
            items = [x.get("path", "") for x in data["tree"] if isinstance(x, dict)]
        elif isinstance(data, list):
            for x in data:
                if isinstance(x, str):
                    items.append(x)
                elif isinstance(x, dict):
                    items.append(x.get("name") or x.get("path") or "")
        names = set()
        for p in items:
            base = str(p).replace("\\", "/").rsplit("/", 1)[-1].strip()
            if base.lower().endswith(".png"):
                base = base[:-4]
            if base:
                names.add(base.upper())
        if not names:
            warn("台标清单为空")
            return None
        print(f"LOGO_INDEX_LOADED names={len(names)}")
        return names
    except Exception as e:
        warn(f"台标清单读取失败: {e}")
        return None


def render_logo_url(template, name):
    def enc(v):
        return urllib.parse.quote(v, safe="")
    out = template.replace("{name|uppercase}", enc(name.upper()))
    out = out.replace("{name|lowercase}", enc(name.lower()))
    out = out.replace("{name}", enc(name))
    return out


def match_epg(epg_lookup, name, tvg, aliases):
    if not epg_lookup:
        return None
    seen = set()
    for k in (aliases.get(name), aliases.get(tvg), tvg, name):
        if not k:
            continue
        kl = str(k).strip().lower()
        if not kl or kl in seen:
            continue
        seen.add(kl)
        rec = epg_lookup.get(kl)
        if rec:
            return rec
    return None


def resolve_logo(name, tvg, epg_rec, rules, logo_index, base_logo):
    if epg_rec and epg_rec.get("icon"):
        return epg_rec["icon"]
    provider = (rules.get("logo_provider") or "").strip()
    if not provider:
        return base_logo or ""
    logo_names = rules.get("logo_names") or {}
    cands = []

    def add(v):
        v = (v or "").strip()
        if v and v.upper() not in [c.upper() for c in cands]:
            cands.append(v)

    add(logo_names.get(name))
    add(logo_names.get(tvg))
    add(name)
    add(tvg)
    if epg_rec:
        for n in epg_rec.get("names", []):
            add(n)
    if logo_index is not None:
        for c in cands:
            if c.upper() in logo_index:
                return render_logo_url(provider, c)
        return base_logo or ""
    explicit = logo_names.get(name) or logo_names.get(tvg)
    if explicit:
        return render_logo_url(provider, explicit)
    return render_logo_url(provider, name)


def build_m3u(out_groups, rules, epg_url, base_info=None, epg_lookup=None, logo_index=None):
    """生成 m3u 头部与每地址一条 (EXTINF 行, rtp:// 组播地址) 列表。

    EXTINF/tvg/回看只计算一次；dx.m3u 与 fcc.m3u 由同一份行列表按各自地址模板渲染，
    从结构上保证两文件除地址行外逐行一致（不依赖两次调用的确定性）。
    返回 (header, items, counters)；counters = (n_ch, n_catchup, n_id, n_logo, n_no_catchup)。
    """
    if epg_url:
        header = f'#EXTM3U x-tvg-url="{epg_url}"'
    elif base_info and base_info.get("header"):
        header = base_info["header"]
    else:
        header = "#EXTM3U"
    catchup_tpl = rules.get("catchup_template") or DEFAULT_CATCHUP
    replay_over = rules.get("replay_overrides") or {}
    replay_addr = {
        key(k): v for k, v in (rules.get("replay_by_address") or {}).items() if v
    }
    tvg_aliases = rules.get("tvg_aliases") or {}
    epg_aliases = rules.get("epg_aliases") or {}
    base_tvg = (base_info or {}).get("tvg") or {}
    base_ids = (base_info or {}).get("ids") or {}
    base_logos = (base_info or {}).get("logos") or {}
    base_catch = (base_info or {}).get("catchup") or {}
    base_channel_smil = {}
    for (nm, _a), url in base_catch.items():
        base_channel_smil.setdefault(nm, url)
    items = []
    n_ch = n_catchup = n_id = n_logo = n_no_catchup = 0
    for g, blocks in out_groups.items():
        for name, addrs in blocks:
            tvg = base_tvg.get(name) or tvg_aliases.get(name) or name
            epg_rec = match_epg(epg_lookup, name, tvg, epg_aliases)
            tvg_id = (epg_rec.get("id") if epg_rec else "") or base_ids.get(name) or ""
            logo = resolve_logo(
                name, tvg, epg_rec, rules, logo_index, base_logos.get(name)
            )
            fallback = (
                base_channel_smil.get(name)
                or next((replay_addr[key(a)] for a in addrs if key(a) in replay_addr), None)
            )
            ch_has_catchup = False
            for a in addrs:
                smil = (
                    base_catch.get((name, key(a)))
                    or replay_over.get(name)
                    or replay_addr.get(key(a))
                    or fallback
                )
                # 无回看地址：完全省略 catchup / catchup-source，绝不写空属性。
                attr = catchup_tpl.replace("{url}", smil) if smil else ""
                if smil:
                    n_catchup += 1
                    ch_has_catchup = True
                attrs = ["#EXTINF:-1"]
                if tvg_id:
                    attrs.append(f'tvg-id="{attr_value(tvg_id)}"')
                attrs.append(f'tvg-name="{attr_value(tvg)}"')
                if logo:
                    attrs.append(f'tvg-logo="{attr_value(logo)}"')
                attrs.append(f'group-title="{attr_value(g)}"')
                items.append((" ".join(attrs) + attr + "," + name, a))
            if tvg_id:
                n_id += 1
            if logo:
                n_logo += 1
            if not ch_has_catchup:
                n_no_catchup += 1
            n_ch += 1
    return header, items, (n_ch, n_catchup, n_id, n_logo, n_no_catchup)


def write_m3u(path, header, items, addr_template=None):
    """按地址模板渲染行列表并写文件；默认模板为空 → 地址行保持 rtp:// 组播。"""
    tpl = (addr_template or "").strip()
    lines = [header]
    for extinf, a in items:
        lines.append(extinf)
        # 仅地址行按模板转换（输出地址已全量断言为 rtp://IP:端口，非组播形态到不了这里）；
        # txt 与 key() 内部保持 rtp://
        lines.append(m3u_addr(a, tpl))
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return len(items)


def main():
    ap = argparse.ArgumentParser(
        description="把抓取到的频道表清洗成 dx.txt / dx.m3u / fcc.m3u（规则来自本地 JSON）"
    )
    ap.add_argument("--channels", required=True, help="parse-channel-list.py 生成的 channels.json")
    ap.add_argument("--rules", default=None, help="清洗规则 JSON（模板 config/playlist-rules.example.json）")
    ap.add_argument("--out-dir", default="capture/playlist", help="输出目录（默认 capture/playlist）")
    ap.add_argument("--basename", default="dx", help="输出文件名前缀（默认 dx → dx.txt / dx.m3u）")
    ap.add_argument("--fcc-name", default=None,
                    help="FCC 播放列表文件名（默认随 basename：dx → fcc.m3u，其他前缀 → <basename>-fcc.m3u）")
    ap.add_argument("--epg-url", default=None, help="写入 m3u 头部的 x-tvg-url（覆盖 rules.epg_url）")
    ap.add_argument("--include-pip", action="store_true", help="保留“画中画”频道（默认跳过）")
    ap.add_argument("--baseline-dir", default=None,
                    help="基线目录（含 dx.txt/dx.m3u）：启用方案 B 增量更新，保留基线独有频道")
    ap.add_argument("--epg-file", default=None,
                    help="本地 XMLTV（.xml 或 .xml.gz）；不传则按 rules.epg_url 联网拉取")
    ap.add_argument("--logo-index-file", default=None,
                    help="本地台标清单 JSON（Gitee git tree 或文件名数组）；不传则按 rules.logo_index_url 拉取")
    args = ap.parse_args()

    # CLI 文件名参数前置校验（Kimi R4-P2-4）：此前 --fcc-name 校验在写完 dx.txt/dx.m3u
    # 之后——传错路径时报参数错误但前两个文件已经落盘；--basename 拼进输出路径，
    # 传 ../xxx 会把文件写到 --out-dir 之外
    for label, v in (("basename", args.basename), ("fcc-name", args.fcc_name)):
        if v is not None and (v != os.path.basename(v) or v in ("", ".", "..")):
            die(f"{label} 只能是纯文件名（不含路径分隔符）: {v}", 2)
    # R5-P2-6：fcc 产物名与主产物同名时，无模板会误删刚写出的主产物（os.remove 残留清理）、
    # 有模板会把 dx.txt/dx.m3u 覆盖成 FCC 地址——两种路径都毁掉订阅文件，直接拒绝
    if args.fcc_name and args.fcc_name in (args.basename + ".txt", args.basename + ".m3u"):
        die(f"--fcc-name 不能与主产物 {args.basename}.txt / {args.basename}.m3u 同名: {args.fcc_name}", 2)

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

    base_info = None
    dropped_after_merge = {"channels": 0, "addrs": 0}
    if args.baseline_dir:
        base_txt = os.path.join(args.baseline_dir, args.basename + ".txt")
        base_m3u = os.path.join(args.baseline_dir, args.basename + ".m3u")
        base_groups = parse_baseline_txt(base_txt)
        base_info = parse_baseline_m3u(base_m3u)
        out_groups = merge_with_baseline(base_groups, out_groups, rules, log)
        # 屏蔽规则兜底（Kimi R4-P1）：drop_names/drop_groups 在合并前已跑过一次，
        # 基线合并会把基线里已有但被屏蔽的频道按 kept_only 原样复活——合并后再兜一遍
        out_groups, dropped_after_merge = reapply_drops(out_groups, rules, log)

    epg_lookup = None
    if rules.get("epg_lookup", True) and (args.epg_file or epg_url):
        epg_lookup = load_epg_lookup(args.epg_file, None if args.epg_file else epg_url)

    # 输出契约断言（全量地址 rtp://组播 + 无同名频道 + 无跨组重复地址），违规 die 指名
    check_output_contract(out_groups)

    logo_index = None
    logo_provider = (rules.get("logo_provider") or "").strip()
    logo_index_file = args.logo_index_file
    logo_index_url = rules.get("logo_index_url") or ""
    if logo_provider and (logo_index_file or logo_index_url):
        logo_index = load_logo_index(
            logo_index_file, None if logo_index_file else logo_index_url
        )
        if logo_index is None:
            logo_index = set()
            warn("台标清单不可用，本次仅保留基线 tvg-logo")

    os.makedirs(args.out_dir, exist_ok=True)
    txt_path = os.path.join(args.out_dir, args.basename + ".txt")
    m3u_path = os.path.join(args.out_dir, args.basename + ".m3u")
    n_ch, n_addr = write_txt(txt_path, out_groups)
    header, items, (m_ch, n_catchup, n_id, n_logo, n_no_catchup) = build_m3u(
        out_groups, rules, epg_url, base_info, epg_lookup, logo_index
    )
    m_addr = write_m3u(m3u_path, header, items)  # dx.m3u：固定 rtp:// 组播（m3u_addr_template 已废弃）

    # fcc.m3u：与 dx.m3u 同频道/元数据/回看，仅地址行换成 rtp2httpd+FCC 单播（未配置模板则不生成）
    fcc_tpl = (rules.get("fcc_m3u_addr_template") or "").strip()
    fcc_name = args.fcc_name or ("fcc.m3u" if args.basename == "dx" else args.basename + "-fcc.m3u")
    fcc_path = None
    if fcc_tpl:
        fcc_path = os.path.join(args.out_dir, fcc_name)
        f_addr = write_m3u(fcc_path, header, items, addr_template=fcc_tpl)
    else:
        # 路由器每次清空 WORK 不受影响；PC 手动复用同一 out-dir 时清理残留旧产物，
        # 避免被误当成最新文件
        stale = os.path.join(args.out_dir, fcc_name)
        if os.path.exists(stale):
            warn(f"未配置 fcc_m3u_addr_template，删除残留旧产物: {stale}")
            os.remove(stale)

    for line in log:
        print("  " + line)
    # run-daily 的 guard 据此把基线计数扣掉屏蔽删除量（R5-P1-1）；未启用基线合并时无此行
    if dropped_after_merge["channels"] or dropped_after_merge["addrs"]:
        print("DROPPED_AFTER_MERGE channels=%d addrs=%d"
              % (dropped_after_merge["channels"], dropped_after_merge["addrs"]))
    print(f"CHANNELS={n_ch} ADDRS={n_addr} GROUPS={len(out_groups)}")
    print(f"TXT_OK {txt_path}")
    print(
        f"M3U_OK {m3u_path} channels={m_ch} addrs={m_addr} catchup={n_catchup} "
        f"no_catchup_channels={n_no_catchup} tvg_id={n_id} tvg_logo={n_logo}"
    )
    if fcc_tpl:
        print(
            f"FCC_M3U_OK {fcc_path} channels={m_ch} addrs={f_addr} catchup={n_catchup} "
            f"no_catchup_channels={n_no_catchup} tvg_id={n_id} tvg_logo={n_logo}"
        )
    print("DONE")


if __name__ == "__main__":
    main()

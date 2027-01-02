#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重放机顶盒认证，批量拉取官方 EPG（直播频道列表 + 每频道当天节目单）。

背景：节目单接口 channelProgData.jsp 以 channelIndex 为参数，只有先拿到直播频道列表
（channelListDataByTypeId.jsp，返回当前直播频道列表及顺序）才知道每个 index 对应哪个频道；
两个接口都要求同一有效会话（JSESSIONID Cookie），且必须走 ITV 专网到 EPG 节点。

流程（在路由器上执行 wget，PC 只下发脚本与打包结果）：
  1. 临时策略路由：`ip rule add to <EPG节点> lookup <ITV_TABLE> priority <PRIO>`（trap 清理）
  2. POST ValidAuthenticationHWCTC.jsp（参数来自本地参数文件，认证 body 经 base64 落
     0600 文件走 --post-file，不进 argv/脚本明文——与 fetch-channels/refetch-channel-list
     同方案，R5-P2-4）→ 校验 isSucessed = true
  3. GET  live channel list（?categoryId=...&stbType=...）→ parent.getData({...total, dataList})
  4. 依次 GET channelProgData.jsp?channelIndex=1..N → parent.getProgData([...])
  5. 打包 tar.gz 拉回本地解析，输出结构化 JSON（含元数据）

用法：
  python3 scripts/epg/refetch-epg.py --env config/capture.env --out capture/epg
  python3 scripts/epg/refetch-epg.py --env config/capture.env --limit 5 --out /tmp/epg_smoke

退出码：0 成功 / 1 认证或接口失败 / 2 配置错误

说明：
  * --limit N 仅拉前 N 个频道，用于冒烟验证；
  * 官方 EPG 只提供“当天”节目单（实测仅覆盖部分直播频道，其余为空），不是多天回看 EPG；
  * 频道数与是否有节目随平台/时段变化，不要写死。"""
import argparse
import base64
import datetime
import io
import json
import os
import pathlib
import re
import sys
import tarfile
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _load(rel, name):
    import importlib.util
    p = ROOT / rel
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


router = _load("scripts/lib/router-ssh.py", "router_ssh")

REMOTE_TMP = "/tmp/epg_rf /tmp/epg_rf.tgz /tmp/epg_rf_run.sh"


def build_auth_body(p):
    f = p["form"]
    uid = f.get("UserID", "")
    uid_auth = urllib.parse.quote(urllib.parse.quote(uid, safe=""), safe="")
    mac_enc = urllib.parse.quote(f.get("mac", ""), safe="")
    vals = [
        ("UserID", uid_auth), ("Lang", f.get("Lang", "1")), ("SupportHD", f.get("SupportHD", "1")),
        ("NetUserID", ""), ("Authenticator", f.get("Authenticator", "")), ("STBType", f.get("STBType", "")),
        ("STBVersion", f.get("STBVersion", "")), ("conntype", f.get("conntype", "4")),
        ("STBID", f.get("STBID", "")), ("templateName", f.get("templateName", "")),
        ("areaId", f.get("areaId", "")), ("userToken", f.get("userToken", "")),
        ("userGroupId", f.get("userGroupId", "1")), ("productPackageId", ""), ("mac", mac_enc),
        ("UserField", f.get("UserField", "2")), ("SoftwareVersion", f.get("SoftwareVersion", "")),
        ("IsSmartStb", "0"), ("desktopId", ""), ("stbmaker", ""), ("XMPPCapability", ""),
        ("ChipID", ""), ("VIP", ""),
    ]
    return "&".join(f"{k}={v}" for k, v in vals)


def split_hostport(s):
    if ":" not in s:
        raise SystemExit(f"[config] epg.node 应为 ip:port，实际为 {s!r}")
    host, port = s.rsplit(":", 1)
    if not re.match(r"^[0-9A-Za-z.\-]+$", host) or not re.fullmatch(r"[0-9]+", port):
        raise SystemExit(f"[config] epg.node 非法: {s!r}")
    return host, port


def remote_script(p, cfg, limit):
    host, port = split_hostport(p["epg"]["node"])
    body = build_auth_body(p)
    table = str(cfg.get("ITV_TABLE", "100"))
    prio = str(cfg.get("EPG_RULE_PRIO", "999"))
    live_path = cfg.get("EPG_LIVE_PATH") or "/EPG/jsp/liveplay_30/en/channelListDataByTypeId.jsp"
    prog_path = cfg.get("EPG_PROG_PATH") or "/EPG/jsp/tools/JSPTools/channelProgData.jsp"
    category = cfg.get("EPG_CATEGORY_ID", "")
    if not category or set(category) == {"0"}:
        raise SystemExit("[config] 请在 env 里填 EPG_CATEGORY_ID（从抓包的 channelListDataByTypeId 请求参数里抄）")
    stbtype = (p.get("form") or {}).get("STBType", "")
    # R5-P2-4：categoryId 进入远端单引号 URL，含单引号即截断注入；白名单收窄
    if not re.fullmatch(r"[A-Za-z0-9._:-]*", category):
        raise SystemExit(f"[config] EPG_CATEGORY_ID 含非法字符: {category!r}")
    for v in (live_path, prog_path):
        if not v.startswith("/") or any(c in v for c in "'\"`$ "):
            raise SystemExit(f"[config] EPG 路径非法: {v!r}")
    lim = int(limit or 0)
    # R5-P2-4：认证 body 经 base64 落 0600 文件走 --post-file（--post-data 进 argv）；
    # 凭据文件由 trap 在退出时删除（结果目录保留给 PC 拉取 tar 包）
    body_b64 = base64.b64encode(body.encode("utf-8")).decode("ascii")
    s = r"""#!/bin/sh
set -u
umask 077
ip rule add to __HOST__ lookup __TABLE__ priority __PRIO__ 2>/dev/null
trap 'rm -f /tmp/epg_rf/auth.html /tmp/epg_rf/cj.txt /tmp/epg_rf/post1.txt; ip rule del to __HOST__ lookup __TABLE__ priority __PRIO__ 2>/dev/null' EXIT
rm -rf /tmp/epg_rf /tmp/epg_rf.tgz
mkdir -p /tmp/epg_rf
echo __BODY_B64__ | base64 -d > /tmp/epg_rf/post1.txt
wget -T 10 -q -O /tmp/epg_rf/auth.html --save-cookies /tmp/epg_rf/cj.txt --keep-session-cookies \
  --header='Content-Type: application/x-www-form-urlencoded' \
  --post-file=/tmp/epg_rf/post1.txt 'http://__HOST__:__PORT__/EPG/jsp/ValidAuthenticationHWCTC.jsp'
if ! grep -aq 'isSucessed = true' /tmp/epg_rf/auth.html 2>/dev/null; then echo FAIL_AUTH; exit 1; fi
echo AUTH_OK
wget -T 12 -q -O /tmp/epg_rf/chanlist.html --load-cookies /tmp/epg_rf/cj.txt \
  'http://__HOST__:__PORT____LIVE_PATH__?categoryId=__CATEGORY__&stbType=__STBTYPE__'
echo "CHANLIST_SIZE=$(wc -c < /tmp/epg_rf/chanlist.html 2>/dev/null || echo 0)"
N=$(sed -n 's/.*"total"[ ]*:[ ]*\([0-9][0-9]*\).*/\1/p' /tmp/epg_rf/chanlist.html | head -1)
if [ -z "$N" ] || [ "$N" = "0" ]; then echo FAIL_CHANLIST; exit 1; fi
echo "TOTAL=$N"
MAX=__LIMIT__
if [ "$MAX" -le 0 ] || [ "$MAX" -gt "$N" ]; then MAX=$N; fi
echo "FETCH_MAX=$MAX"
i=1
while [ "$i" -le "$MAX" ]; do
  wget -T 10 -q -O /tmp/epg_rf/p_$i.html --load-cookies /tmp/epg_rf/cj.txt \
    'http://__HOST__:__PORT____PROG_PATH__?channelIndex='$i
  i=$((i+1))
done
tar -czf /tmp/epg_rf.tgz -C /tmp epg_rf
echo "TAR_SIZE=$(wc -c < /tmp/epg_rf.tgz)"
echo DONE
"""
    for k, v in {
        "__HOST__": host, "__PORT__": port, "__BODY_B64__": body_b64, "__TABLE__": table, "__PRIO__": prio,
        "__LIVE_PATH__": live_path, "__PROG_PATH__": prog_path, "__CATEGORY__": category,
        "__STBTYPE__": urllib.parse.quote(stbtype, safe=""), "__LIMIT__": str(lim),
    }.items():
        s = s.replace(k, v)
    return s


def extract_json_obj(text, marker):
    """从 `parent.getData({...})` 这类文本里截出括号平衡的 JSON 片段。"""
    i = text.find(marker)
    if i < 0:
        return None
    i = text.find("(", i + len(marker) - 1)
    if i < 0:
        return None
    start = i + 1
    depth, in_str, esc = 0, False, False
    for j in range(start, len(text)):
        ch = text[j]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth == 0:
                return text[start:j + 1]
    return None


def parse_chanlist(html):
    frag = extract_json_obj(html, "parent.getData")
    if not frag:
        return []
    d = json.loads(frag)
    return d.get("dataList") or []


def parse_prog_page(html):
    frag = extract_json_obj(html, "parent.getProgData")
    progs = []
    if frag:
        for x in json.loads(frag):
            progs.append({
                "name": urllib.parse.unquote(x.get("record_name", "")),
                "start": x.get("record_beginTime"),
                "end": x.get("record_endsTime"),
                "day": x.get("record_day"),
                "id": x.get("record_id"),
                "code": x.get("record_telecomcode"),
                "type": x.get("record_type"),
            })
    m = re.search(r"queryEnd\s*=\s*(\d+)", html or "")
    return progs, (int(m.group(1)) if m else None)


def main(argv=None):
    ap = argparse.ArgumentParser(description="重放认证并批量抓取官方 EPG 节目单")
    ap.add_argument("--env", default="config/capture.env")
    ap.add_argument("--params", default="", help="认证参数 JSON（默认取 env 的 AUTH_PARAMS）")
    ap.add_argument("--out", default="capture/epg", help="输出目录（默认 capture/epg）")
    ap.add_argument("--limit", type=int, default=0, help="只拉前 N 个频道（冒烟测试用，0=全部）")
    args = ap.parse_args(argv)

    cfg = router.load_settings(args.env if os.path.isfile(args.env) else None)
    params_path = args.params or cfg.get("AUTH_PARAMS") or "config/stb-auth-params.json"
    if not os.path.isfile(params_path):
        print(f"[config] 找不到认证参数文件: {params_path}", file=sys.stderr)
        return 2
    with open(params_path, encoding="utf-8") as f:
        p = json.load(f)
    if "REPLACE" in str(p.get("form", {}).get("Authenticator", "")):
        print("[config] 认证参数仍是占位符，请填入真实抓包结果", file=sys.stderr)
        return 2

    script = remote_script(p, cfg, args.limit)
    # R5-P2-4：脚本经 base64 上传（不再 heredoc，脚本含认证 body 的 base64）+ chmod 600；
    # run 抛异常时 finally 兜底清远端临时文件（凭据文件 trap 已清，结果目录在拉包后才清）
    script_b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
    cmd = (f"echo {script_b64} | base64 -d > /tmp/epg_rf_run.sh && chmod 600 /tmp/epg_rf_run.sh "
           f"&& sh /tmp/epg_rf_run.sh; echo RC=$?")
    try:
        rc, out, err = router.run(cfg, cmd, timeout=420)
    finally:
        # 兜底清理保留 /tmp/epg_rf.tgz——成功路径还要拉它（拉完由下方 REMOTE_TMP 全量清理）；
        # 失败路径若脚本已跑过其凭据文件已被 trap 清掉
        try:
            router.run(cfg, "rm -rf /tmp/epg_rf /tmp/epg_rf_run.sh", timeout=20)
        except Exception:
            pass
    print(out.strip())
    if err.strip():
        print("--- stderr ---\n" + err.strip(), file=sys.stderr)
    if "FAIL_AUTH" in out or "FAIL_CHANLIST" in out or "DONE" not in out:
        router.run(cfg, "rm -rf " + REMOTE_TMP, timeout=20)
        print("[失败] 认证或 EPG 接口请求失败：检查参数是否过期、EPG 节点是否变了、categoryId/stbType 是否正确。")
        return 1

    tar_bytes = router.run_bytes(cfg, "cat /tmp/epg_rf.tgz", timeout=120)
    router.run(cfg, "rm -rf " + REMOTE_TMP, timeout=20)
    if not tar_bytes:
        print("[失败] 未能拉回结果压缩包")
        return 1

    names = {}
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        for m in tf.getmembers():
            if m.isfile():
                names[os.path.basename(m.name)] = tf.extractfile(m).read()
    chanlist_html = names.get("chanlist.html", b"").decode("utf-8", "replace")
    data_list = parse_chanlist(chanlist_html)
    if not data_list:
        print("[失败] 直播频道列表里没有 dataList（可能类别 ID 不对或需要重新登录）")
        return 1

    chans = []
    for i, item in enumerate(data_list, 1):
        page = names.get(f"p_{i}.html", b"").decode("utf-8", "replace")
        progs, qend = parse_prog_page(page)
        chans.append({
            "index": item.get("CHANNELINDEX", i),
            "name": item.get("CHANNELNAME", ""),
            "channel_id": item.get("CHANNELID", ""),
            "definition": item.get("DEFINITION"),
            "sort": item.get("sort"),
            "program_count": len(progs),
            "query_end": qend,
            "programs": progs,
        })

    fetched = sum(1 for i in range(1, len(data_list) + 1) if f"p_{i}.html" in names)
    with_data = sum(1 for c in chans if c["program_count"] > 0)
    total_progs = sum(c["program_count"] for c in chans)
    days = sorted({p["day"] for c in chans for p in c["programs"] if p.get("day")})
    result = {
        "fetched_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "partial": fetched < len(data_list),
        "channel_total": len(data_list),
        "fetched_channels": fetched,
        "channels_with_programs": with_data,
        "total_programs": total_progs,
        "days": days,
        "channels": chans,
    }
    os.makedirs(args.out, exist_ok=True)
    out_path = os.path.join(args.out, "official-epg.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(f"直播频道 {len(data_list)} 个（本次抓取 {fetched} 个），有节目 {with_data} 个，"
          f"节目共 {total_progs} 条，日期 {days}")
    if result["partial"]:
        print("[提示] 本次为部分抓取（--limit），partial=true")
    print(f"已保存: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重放机顶盒认证，向 EPG 节点重新拉取官方直播频道表（无需机顶盒在线）。

原理（全部在路由器上由 wget 完成，PC 只负责下发脚本与拉回结果）：
  1. 路由器临时加策略路由：`ip rule add to <EPG节点> lookup <ITV_TABLE> priority <PRIO>`
     （EPG 节点在 ITV 专网内，必须走 br-itv / itv 接口；trap 保证退出时删除）
  2. wget 带 cookie jar POST ValidAuthenticationHWCTC.jsp（参数来自 config/stb-auth-params.json，
     认证 body 经 base64 落 0600 文件走 --post-file，不进 argv/脚本明文）
     → 期望正文含 `isSucessed = true`，并拿到本次会话的 UserToken
  3. wget 带同一 cookie jar POST getchannellistHWCTC.jsp（UserToken + tempKey + stbid，
     body 由远端 printf 运行时展开 $UT 后同样走 --post-file）
     → 返回频道列表页面（ChannelCount=...）
  4. gzip 经 SSH 拉回本地，解析为结构化频道表并写 m3u/txt；与上次结果做差异对比

用法：
  python3 scripts/iptv/refetch-channel-list.py --env config/capture.env
  python3 scripts/iptv/refetch-channel-list.py --env config/capture.env --out capture/channels --save-html capture/raw/channels.html

退出码：0 成功 / 1 认证或请求失败 / 2 配置或环境错误

注意：
  * 参数有效期未知：Authenticator / userToken / tempKey 来自某次机顶盒认证抓包，过期后会返回
    FAIL_AUTH 或 resignon，此时需要重新抓包更新 config/stb-auth-params.json；
  * wget 必须带 cookie（JSESSIONID）会话，否则频道列表请求会被拒（返回 resignon / 空响应）。"""
import argparse
import base64
import gzip
import importlib.util
import json
import os
import pathlib
import re
import sys
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _load(rel, name):
    p = ROOT / rel
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


router = _load("scripts/lib/router-ssh.py", "router_ssh")
chanmod = _load("scripts/iptv/parse-channel-list.py", "parse_channel_list")

REMOTE_TMP = ["/tmp/rf_auth.html", "/tmp/rf_list.html", "/tmp/rf_cj.txt",
              "/tmp/rf_p1.txt", "/tmp/rf_p2.txt", "/tmp/rf_run.sh"]

# R5-P2-4：tempKey/stbid/UserID 会替换进远端脚本，值来自抓包 JSON——只允许表单
# 安全字符（alnum + base64 + URL 编码符号），含 $ ` " ' \ 空格等即拒绝，杜绝 shell 注入
FORM_VALUE_RE = re.compile(r"[A-Za-z0-9+/=._@%~:-]*\Z")


def _check_form_value(label, v):
    if not FORM_VALUE_RE.fullmatch(v or ""):
        raise SystemExit(f"[config] {label} 含表单外字符，无法安全下发: {v!r}")
    return v or ""


def build_auth_body(p):
    """按抓包中 ValidAuthentication 请求的表单结构组装 body（字段值全部来自参数文件）。"""
    f = p["form"]
    uid = f.get("UserID", "")
    # 抓包显示：ValidAuthentication 的 UserID 经过二次 URL 编码（@ -> %2540），
    # getchannellist 的 UserID 只编码一次（@ -> %40）；mac 也按 URL 编码发送。
    uid_auth = urllib.parse.quote(urllib.parse.quote(uid, safe=""), safe="")
    mac_enc = urllib.parse.quote(f.get("mac", ""), safe="")
    vals = [
        ("UserID", uid_auth),
        ("Lang", f.get("Lang", "1")),
        ("SupportHD", f.get("SupportHD", "1")),
        ("NetUserID", ""),
        ("Authenticator", f.get("Authenticator", "")),
        ("STBType", f.get("STBType", "")),
        ("STBVersion", f.get("STBVersion", "")),
        ("conntype", f.get("conntype", "4")),
        ("STBID", f.get("STBID", "")),
        ("templateName", f.get("templateName", "")),
        ("areaId", f.get("areaId", "")),
        ("userToken", f.get("userToken", "")),
        ("userGroupId", f.get("userGroupId", "1")),
        ("productPackageId", ""),
        ("mac", mac_enc),
        ("UserField", f.get("UserField", "2")),
        ("SoftwareVersion", f.get("SoftwareVersion", "")),
        ("IsSmartStb", "0"),
        ("desktopId", ""),
        ("stbmaker", ""),
        ("XMPPCapability", ""),
        ("ChipID", ""),
        ("VIP", ""),
    ]
    return "&".join(f"{k}={v}" for k, v in vals)


def split_hostport(s):
    if ":" not in s:
        raise SystemExit(f"[config] epg.node 应为 ip:port，实际为 {s!r}")
    host, port = s.rsplit(":", 1)
    if not re.match(r"^[0-9A-Za-z.\-]+$", host) or not re.fullmatch(r"[0-9]+", port):
        raise SystemExit(f"[config] epg.node 非法: {s!r}")
    return host, port


def remote_script(p, cfg):
    host, port = split_hostport(p["epg"]["node"])
    body = build_auth_body(p)
    tempkey = _check_form_value("tempKey", p.get("tempKey", ""))
    stbid6 = _check_form_value(
        "stbid",
        (p.get("form") or {}).get("stbid") or (p.get("form") or {}).get("STBID", "")[-6:])
    table = cfg.get("ITV_TABLE", "100")
    prio = cfg.get("EPG_RULE_PRIO", "999")
    uid_list = _check_form_value(
        "UserID", urllib.parse.quote((p.get("form") or {}).get("UserID", ""), safe=""))
    # R5-P2-4：认证 body 经 base64 落 0600 文件走 --post-file——--post-data 的参数在
    # /proc/<pid>/cmdline 本机任意用户可读（与 fetch-channels.py R4-P2-1 同方案）；
    # 凭据文件由 trap 在脚本退出时立即删除（结果页 rf_list.html 保留给 PC 拉取）
    body_b64 = base64.b64encode(body.encode("utf-8")).decode("ascii")
    s = r"""#!/bin/sh
set -u
umask 077
ip rule add to __HOST__ lookup __TABLE__ priority __PRIO__ 2>/dev/null
trap 'rm -f /tmp/rf_auth.html /tmp/rf_cj.txt /tmp/rf_p1.txt /tmp/rf_p2.txt; ip rule del to __HOST__ lookup __TABLE__ priority __PRIO__ 2>/dev/null' EXIT
rm -f /tmp/rf_auth.html /tmp/rf_list.html /tmp/rf_cj.txt
echo __BODY_B64__ | base64 -d > /tmp/rf_p1.txt
wget -T 10 -q -O /tmp/rf_auth.html --save-cookies /tmp/rf_cj.txt --keep-session-cookies \
  --header='Content-Type: application/x-www-form-urlencoded' \
  --post-file=/tmp/rf_p1.txt \
  'http://__HOST__:__PORT__/EPG/jsp/ValidAuthenticationHWCTC.jsp'
if ! grep -aq 'isSucessed = true' /tmp/rf_auth.html 2>/dev/null; then
  echo FAIL_AUTH
  exit 1
fi
UT=$(awk -F"'" '/CTCSetConfig\(.UserToken/{print $4; exit}' /tmp/rf_auth.html)
if [ -z "$UT" ]; then echo FAIL_AUTH; exit 1; fi
echo "USERTOKEN_OK=1"
printf 'conntype=4&UserToken=%s&tempKey=__TEMPKEY__&stbid=__STBID6__&SupportHD=1&UserID=__UIDLIST__&Lang=1' "$UT" > /tmp/rf_p2.txt
wget -T 15 -q -O /tmp/rf_list.html --load-cookies /tmp/rf_cj.txt \
  --header='Content-Type: application/x-www-form-urlencoded' \
  --post-file=/tmp/rf_p2.txt \
  'http://__HOST__:__PORT__/EPG/jsp/getchannellistHWCTC.jsp'
echo "SIZE=$(wc -c < /tmp/rf_list.html 2>/dev/null || echo 0)"
grep -ao "ChannelCount','[0-9]*'" /tmp/rf_list.html 2>/dev/null | head -1
if grep -aq 'resignon' /tmp/rf_list.html 2>/dev/null; then echo RESIGNON; exit 1; fi
exit 0
"""
    for k, v in {
        "__HOST__": host, "__PORT__": port, "__BODY_B64__": body_b64, "__TEMPKEY__": tempkey,
        "__STBID6__": stbid6, "__TABLE__": str(table), "__PRIO__": str(prio), "__UIDLIST__": uid_list,
    }.items():
        s = s.replace(k, v)
    return s


def norm_pair(c):
    u = re.sub(r"\?.*$", "", c.get("multicast") or "")
    return (c.get("name"), u)


def main(argv=None):
    ap = argparse.ArgumentParser(description="重放认证并刷新官方频道表")
    ap.add_argument("--env", default="config/capture.env")
    ap.add_argument("--params", default="", help="认证参数 JSON（默认取 env 里的 AUTH_PARAMS）")
    ap.add_argument("--out", default="capture/channels", help="输出目录（默认 capture/channels）")
    ap.add_argument("--save-html", default="", help="把原始频道列表 HTML 另存到这个路径（可选，含会话数据）")
    args = ap.parse_args(argv)

    cfg = router.load_settings(args.env if os.path.isfile(args.env) else None)
    params_path = args.params or cfg.get("AUTH_PARAMS") or "config/stb-auth-params.json"
    if not os.path.isfile(params_path):
        print(f"[config] 找不到认证参数文件: {params_path}（可从 config/stb-auth-params.example.json 复制）",
              file=sys.stderr)
        return 2
    with open(params_path, encoding="utf-8") as f:
        p = json.load(f)
    if "REPLACE" in str(p.get("form", {}).get("Authenticator", "")):
        print("[config] 认证参数仍是占位符，请填入真实抓包结果", file=sys.stderr)
        return 2

    script = remote_script(p, cfg)
    # R5-P2-4：脚本经 base64 上传（不再用 heredoc，脚本含认证 body 的 base64），
    # chmod 600 收紧；run 抛异常（超时/断连）时 finally 兜底清远端临时文件
    script_b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
    cmd = (f"echo {script_b64} | base64 -d > /tmp/rf_run.sh && chmod 600 /tmp/rf_run.sh "
           f"&& sh /tmp/rf_run.sh; echo RC=$?")
    try:
        rc, out, err = router.run(cfg, cmd, timeout=90)
    finally:
        # 兜底清理只删凭据文件；rf_list.html 保留——成功路径还要拉它（拉完由
        # 下方 REMOTE_TMP 全量清理），失败路径若脚本已跑过其凭据已被 trap 清掉
        try:
            cred = " ".join(p for p in REMOTE_TMP if p != "/tmp/rf_list.html")
            router.run(cfg, "rm -f " + cred, timeout=20)
        except Exception:
            pass
    print(out.strip())
    if err.strip():
        print("--- stderr ---\n" + err.strip(), file=sys.stderr)

    m = re.search(r"ChannelCount','([0-9]+)'", out or "")
    ok = m and "FAIL_AUTH" not in out and "RESIGNON" not in out and "RC=0" in out
    if not ok:
        router.run(cfg, "rm -f /tmp/rf_list.html", timeout=20)
        print("[失败] 认证或频道列表请求被拒绝：Authenticator/userToken/tempKey 可能已过期，"
              "需要重新抓一次机顶盒认证包并更新参数文件。")
        return 1

    gz = router.run_bytes(cfg, "gzip -c /tmp/rf_list.html", timeout=90)
    router.run(cfg, "rm -f " + " ".join(REMOTE_TMP), timeout=20)
    if not gz or gz[:2] != b"\x1f\x8b":
        print(f"[失败] 拉回频道列表失败（收到 {len(gz or b'')} 字节，不是 gzip）")
        return 1
    html = gzip.decompress(gz).decode("utf-8", "replace")
    if args.save_html:
        os.makedirs(os.path.dirname(os.path.abspath(args.save_html)), exist_ok=True)
        with open(args.save_html, "w", encoding="utf-8") as f:
            f.write(html)

    raw = chanmod.parse_channels(html)
    if not raw:
        print("[失败] 页面里没有解析到 CTCSetConfig('Channel', ...) 记录")
        return 1
    chans = chanmod.sanitize(raw)

    out_dir = args.out
    prev_path = os.path.join(out_dir, "channels.json")
    prev = None
    if os.path.isfile(prev_path):
        with open(prev_path, encoding="utf-8") as f:
            prev = json.load(f)

    st = chanmod.write_outputs(chans, out_dir)
    print(f"解析到 {st['total']} 条频道（常规 {st['main']} / 画中画 {st['pip']}）-> {out_dir}")

    if prev:
        cur_set = {norm_pair(c) for c in chans}
        prev_set = {norm_pair(c) for c in prev}
        print(f"与上次({len(prev)}条)对比：新增 {len(cur_set - prev_set)} 条，消失 {len(prev_set - cur_set)} 条")
        for n, u in sorted(cur_set - prev_set)[:20]:
            print("  +", n, u)
        for n, u in sorted(prev_set - cur_set)[:20]:
            print("  -", n, u)
    return 0


if __name__ == "__main__":
    sys.exit(main())

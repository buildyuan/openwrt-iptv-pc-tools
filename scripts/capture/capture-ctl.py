#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""机顶盒 / EPG 认证抓包：在 OpenWrt 路由器上临时架设抓包网桥并管理生命周期。

子命令：
  start    把 ITV 口与机顶盒口临时桥接为 br-capture（不发 L3 地址），停掉 itv 与 igmpproxy，
           启动 tcpdump 只抓机顶盒 MAC 的单播流量（排除组播/广播），轮转落盘到 /tmp。
  stop     仅停止 tcpdump，保留 /tmp 下的 pcap 文件。
  pull     停止 tcpdump，把全部 pcap 经 gzip 拉回本地 --out-dir，并清理路由器 /tmp 临时文件。
  restore  结束抓包模式：删 br-capture，把 ITV 口还给 br-itv、机顶盒口还给 br-lan，
           ifup itv 并重启 igmpproxy，校验 itv 是否拿到地址、igmpproxy 是否在跑。
  status   只读查看当前网桥 / itv / 策略路由 / 抓包进程状态。

用法：
  python3 scripts/capture/capture-ctl.py start   --env config/capture.env
  python3 scripts/capture/capture-ctl.py pull    --env config/capture.env --out-dir capture/pcap
  python3 scripts/capture/capture-ctl.py restore --env config/capture.env
  python3 scripts/capture/capture-ctl.py status  --env config/capture.env

注意：
  * 抓包期间 ITV 线路被临时占用，电视/路由器的 IPTV 播放会中断，属于预期行为；
  * 抓包文件在路由器 /tmp（内存盘）里，总量 ≈ CAPTURE_ROTATE_MB × CAPTURE_ROTATE_FILES，
    请及时 pull，不要抓包期间重启路由器；
  * 所有网桥操作都用 `ip link` 临时完成，不改 uci；restore 后与抓包前一致。
"""
import argparse
import gzip
import importlib.util
import os
import pathlib
import re
import shlex
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _load_router_ssh():
    p = ROOT / "scripts" / "lib" / "router-ssh.py"
    spec = importlib.util.spec_from_file_location("router_ssh", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


router = _load_router_ssh()

CAP_DEFAULTS = {
    "ITV_PORT": "lan1",
    "STB_PORT": "lan2",
    "LAN_BRIDGE": "br-lan",
    "ITV_BRIDGE": "br-itv",
    "ITV_IFACE": "itv",
    "ITV_TABLE": "100",
    "CAPTURE_BRIDGE": "br-capture",
    "IGMPPROXY_INIT": "/etc/init.d/igmpproxy",
    "CAPTURE_OUT": "/tmp/epg_cap.pcap",
    "CAPTURE_ROTATE_MB": "8",
    "CAPTURE_ROTATE_FILES": "3",
    "STB_MAC": "",
}

PORT_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
INT_RE = re.compile(r"^[0-9]+$")  # [0-9] 而非 \d（R3-1/R5-P3-1：\d 匹配全角等 Unicode 数字）


def q(s):
    return shlex.quote(str(s))


def cfg_get(cfg, key):
    v = cfg.get(key, CAP_DEFAULTS.get(key, ""))
    return v if v != "" else CAP_DEFAULTS.get(key, "")


def validate(cfg, need_mac=True):
    """校验会拼进远程脚本的变量，避免占位符/奇怪字符直接下发到路由器。"""
    for k in ("ITV_PORT", "STB_PORT", "LAN_BRIDGE", "ITV_BRIDGE", "ITV_IFACE", "CAPTURE_BRIDGE"):
        v = cfg_get(cfg, k)
        if not v or not PORT_RE.match(v):
            raise SystemExit(f"[config] {k} 非法或为空: {v!r}")
    for k in ("CAPTURE_ROTATE_MB", "CAPTURE_ROTATE_FILES", "ITV_TABLE"):
        if not INT_RE.match(str(cfg_get(cfg, k))):
            raise SystemExit(f"[config] {k} 必须是整数")
    out = cfg_get(cfg, "CAPTURE_OUT")
    if not out.startswith("/tmp/") or not PORT_RE.match(out.rsplit("/", 1)[-1]):
        raise SystemExit("[config] CAPTURE_OUT 必须是 /tmp/ 下的文件名（例如 /tmp/epg_cap.pcap）")
    if cfg_get(cfg, "ITV_PORT") == cfg_get(cfg, "STB_PORT"):
        raise SystemExit("[config] ITV_PORT 与 STB_PORT 不能是同一个口")
    if need_mac:
        mac = cfg_get(cfg, "STB_MAC")
        if not MAC_RE.match(mac):
            raise SystemExit(
                "[config] STB_MAC 未填写或格式不对（应为 6 组冒号分隔的 16 进制，"
                "如 AA:BB:CC:DD:EE:FF）；请先编辑 config/capture.env")


# ---------------------------------------------------------------- 远程脚本模板

def script_start(cfg):
    b = q(cfg_get(cfg, "CAPTURE_BRIDGE"))
    itv_port = q(cfg_get(cfg, "ITV_PORT"))
    stb_port = q(cfg_get(cfg, "STB_PORT"))
    out = q(cfg_get(cfg, "CAPTURE_OUT"))
    mb = q(cfg_get(cfg, "CAPTURE_ROTATE_MB"))
    files = q(cfg_get(cfg, "CAPTURE_ROTATE_FILES"))
    itv_if = q(cfg_get(cfg, "ITV_IFACE"))
    igmp = q(cfg_get(cfg, "IGMPPROXY_INIT"))
    mac = cfg_get(cfg, "STB_MAC")
    filt = f"ether host {mac} and not ether multicast and not ether broadcast"
    return f"""set -u
echo '=== before:'
brctl show {q(cfg_get(cfg, 'LAN_BRIDGE'))} | head -8
ifdown {itv_if} 2>/dev/null
{igmp} stop 2>/dev/null
for p in {itv_port} {stb_port}; do ip link set "$p" nomaster 2>/dev/null; done
ip link del {b} 2>/dev/null
ip link add name {b} type bridge
ip link set {b} up
ip link set {itv_port} up
ip link set {stb_port} up
ip link set {itv_port} master {b}
ip link set {stb_port} master {b}
sleep 2
rm -f {out}*
tcpdump -i {b} -s 0 -U -w {out} -C {mb} -W {files} '{filt}' >/tmp/epg_capture.log 2>&1 &
echo $! >/tmp/epg_capture.pid
sleep 1
echo '=== capture:'
ps | grep '[t]cpdump' | head -2
echo "pid=$(cat /tmp/epg_capture.pid 2>/dev/null)"
ls -la {out}* 2>/dev/null
echo '=== bridge:'
brctl show {b}
echo '=== log:'
cat /tmp/epg_capture.log 2>/dev/null
"""


def script_stop(cfg):
    out = q(cfg_get(cfg, "CAPTURE_OUT"))
    return f"""kill $(cat /tmp/epg_capture.pid 2>/dev/null) 2>/dev/null
sleep 1
echo "tcpdump_count=$(ps | grep -c '[t]cpdump')"
ls -la {out}* 2>/dev/null
echo '--- log:'
tail -3 /tmp/epg_capture.log 2>/dev/null
"""


def script_restore(cfg):
    b = q(cfg_get(cfg, "CAPTURE_BRIDGE"))
    itv_port = q(cfg_get(cfg, "ITV_PORT"))
    stb_port = q(cfg_get(cfg, "STB_PORT"))
    itv_br = q(cfg_get(cfg, "ITV_BRIDGE"))
    lan_br = q(cfg_get(cfg, "LAN_BRIDGE"))
    itv_if = q(cfg_get(cfg, "ITV_IFACE"))
    table = q(cfg_get(cfg, "ITV_TABLE"))
    igmp = q(cfg_get(cfg, "IGMPPROXY_INIT"))
    return f"""set -u
ip link set {itv_port} nomaster 2>/dev/null
ip link set {stb_port} nomaster 2>/dev/null
ip link del {b} 2>/dev/null
ip link set {itv_port} master {itv_br}
ip link set {stb_port} master {lan_br}
sleep 2
ifup {itv_if}
sleep 10
{igmp} restart 2>/dev/null
sleep 2
echo '=== bridges:'
brctl show {itv_br}
brctl show {lan_br} | head -8
echo '=== itv:'
ip -4 addr show {itv_br} | grep inet || echo 'br-itv has no ipv4 yet'
if ip -4 addr show {itv_br} | grep -q 'inet '; then echo 'CHECK itv-ip: OK'; else echo 'CHECK itv-ip: FAIL'; fi
echo '=== rules:'
echo "lookback_like_rules=$(ip rule | grep -c 'lookup {cfg_get(cfg, 'ITV_TABLE')}')"
echo '=== igmpproxy:'
ps | grep '[i]gmpproxy' | head -2
if ps | grep -q '[i]gmpproxy'; then echo 'CHECK igmpproxy: OK'; else echo 'CHECK igmpproxy: FAIL'; fi
echo '=== itv up:'
ubus call network.interface.{itv_if} status 2>/dev/null | jsonfilter -e '@.up' 2>/dev/null || true
"""


def script_status(cfg):
    return f"""echo '=== bridges:'
for b in {q(cfg_get(cfg, 'ITV_BRIDGE'))} {q(cfg_get(cfg, 'LAN_BRIDGE'))} {q(cfg_get(cfg, 'CAPTURE_BRIDGE'))}; do
  brctl show "$b" 2>/dev/null | head -8 || echo "$b: (absent)"
done
echo '=== itv:'
ip -4 addr show {q(cfg_get(cfg, 'ITV_BRIDGE'))} 2>/dev/null | grep inet || echo 'no ipv4'
echo '=== rules:'
ip rule | grep 'lookup {cfg_get(cfg, "ITV_TABLE")}'
echo '=== igmpproxy:'
ps | grep '[i]gmpproxy' | head -2 || echo 'not running'
echo '=== capture:'
ps | grep '[t]cpdump' | head -2 || echo 'no tcpdump'
ls -la {q(cfg_get(cfg, 'CAPTURE_OUT'))}* 2>/dev/null || true
"""


# ---------------------------------------------------------------- 子命令实现

def ssh_run_or_die(cfg, script, timeout=60):
    try:
        rc, out, err = router.run(cfg, "cat <<'CAPTURE_EOF' | sh\n" + script + "CAPTURE_EOF", timeout=timeout)
    except Exception as e:  # 网络 / 认证 / 超时
        print(f"[ssh] 执行失败: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(2)
    if out:
        print(out.rstrip())
    if err.strip():
        print("--- stderr ---\n" + err.rstrip())
    return rc


def cmd_start(cfg, args):
    validate(cfg)
    print("[start] 切换路由器到抓包模式（ITV 暂停，电视直播会中断）...")
    rc = ssh_run_or_die(cfg, script_start(cfg), timeout=45)
    if rc != 0:
        print(f"[start] 远程脚本退出码 {rc}，请检查上面的输出；需要恢复时执行 restore")
        return 1
    print("\n下一步：对机顶盒断电重启，用遥控器打开 EPG/节目指南页面并翻几个频道，然后执行 pull。")
    return 0


def cmd_stop(cfg, args):
    validate(cfg, need_mac=False)
    ssh_run_or_die(cfg, script_stop(cfg), timeout=30)
    return 0


def cmd_pull(cfg, args):
    validate(cfg, need_mac=False)
    out_dir = pathlib.Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out = cfg_get(cfg, "CAPTURE_OUT")
    prefix = out.rsplit(".", 1)[0] if "." in out.rsplit("/", 1)[-1] else out

    print("[pull] 停止抓包并列出路由器上的文件...")
    rc, listing, err = router.run(
        cfg,
        f"kill $(cat /tmp/epg_capture.pid 2>/dev/null) 2>/dev/null; sleep 1; "
        f"ls -1 {shlex.quote(out)}* {shlex.quote(prefix)}* 2>/dev/null | sort -u",
        timeout=30)
    files = []
    for line in (listing or "").splitlines():
        f = line.strip()
        if f.startswith("/tmp/") and f not in files and not f.endswith(".log"):
            files.append(f)
    if not files:
        print("[pull] 路由器 /tmp 下没有找到抓包文件（是否还没 start / 已经 pull 过？）")
        return 1

    total = 0
    saved = []
    for i, f in enumerate(files):
        try:
            gz = router.run_bytes(cfg, "gzip -c " + shlex.quote(f), timeout=120)
        except Exception as e:
            print(f"[pull] 拉取 {f} 失败: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        if not gz or gz[:2] != b"\x1f\x8b":
            print(f"[pull] {f} 返回内容不是 gzip（{len(gz or b'')} 字节），跳过")
            continue
        data = gzip.decompress(gz)
        dst = out_dir / f"capture_{i}.pcap"
        dst.write_bytes(data)
        saved.append(dst)
        total += len(data)
        print(f"[pull] {f} -> {dst} ({len(data):,} bytes, gz {len(gz):,})")

    # 清理路由器 /tmp 临时文件（保留日志尾部在输出里）
    rc, _, _ = router.run(
        cfg,
        f"rm -f {shlex.quote(out)}* {shlex.quote(prefix)}* /tmp/epg_capture.pid /tmp/epg_capture.log",
        timeout=20)
    print(f"[pull] 共 {len(saved)} 个文件 / {total:,} 字节 -> {out_dir}")
    if not saved:
        return 1
    print("[pull] 路由器 /tmp 临时文件已清理。抓包已完成，请执行 restore 恢复正常 ITV 模式。")
    return 0


def cmd_restore(cfg, args):
    validate(cfg, need_mac=False)
    print("[restore] 恢复路由器正常 ITV 模式（br-itv / br-lan / itv / igmpproxy）...")
    rc, out, err = router.run(cfg, "cat <<'CAPTURE_EOF' | sh\n" + script_restore(cfg) + "CAPTURE_EOF", timeout=90)
    if out:
        print(out.rstrip())
    if err.strip():
        print("--- stderr ---\n" + err.rstrip())
    ok = "CHECK itv-ip: OK" in (out or "") and "CHECK igmpproxy: OK" in (out or "")
    if not ok:
        print("[restore] 自检未全部通过：请检查 itv 是否拿到地址、igmpproxy 是否运行；"
              "必要时在路由器上执行 logread | tail -20 排查。")
        return 1
    print("[restore] 正常 ITV 模式已恢复并通过自检。")
    return 0


def cmd_status(cfg, args):
    validate(cfg, need_mac=False)
    rc = ssh_run_or_die(cfg, script_status(cfg), timeout=30)
    return 0 if rc == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="OpenWrt ITV 抓包网桥与 pcap 拉取（脱敏工具）")
    ap.add_argument("action", choices=["start", "stop", "pull", "restore", "status"])
    ap.add_argument("--env", default="config/capture.env", help="配置文件路径（默认 config/capture.env）")
    ap.add_argument("--out-dir", default="capture/pcap", help="pull 时本地保存目录（默认 capture/pcap）")
    args = ap.parse_args(argv)

    cfg = router.load_settings(args.env if os.path.isfile(args.env) else None)
    # 若显式给了 --env 但文件不存在，给出明确提示而不是静默用默认值
    if args.env and not os.path.isfile(args.env) and args.env != "config/capture.env":
        raise SystemExit(f"[config] 找不到 {args.env}")

    fn = {"start": cmd_start, "stop": cmd_stop, "pull": cmd_pull,
          "restore": cmd_restore, "status": cmd_status}[args.action]
    return fn(cfg, args)


if __name__ == "__main__":
    sys.exit(main())

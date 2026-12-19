#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OpenWrt 路由器 SSH 小工具（供本仓库其它脚本复用，不单独运行）。

连接参数全部来自环境变量或 config/capture.env（示例见 config/capture.env.example）：
  ROUTER_HOST / ROUTER_SSH_USER / ROUTER_SSH_PORT / ROUTER_SSH_KEY / ROUTER_SSH_PWD

优先级：--env 指定的文件 > 进程环境变量 > 内置默认值（ROUTER_HOST 默认 192.168.31.1）。
认证顺序：先试私钥（若文件存在），失败再用密码（若配置了密码）；两者都没有则报错。

安全说明：
  * 不把任何主机、账号、密码写死在代码里；
  * 首次连接自动信任主机指纹（AutoAddPolicy）。对安全要求更高的环境，请自行预置
    known_hosts 并改为 RejectPolicy。
"""
import os
import paramiko

DEFAULTS = {
    "ROUTER_HOST": "192.168.31.1",
    "ROUTER_SSH_USER": "root",
    "ROUTER_SSH_PORT": "22",
    "ROUTER_SSH_KEY": "~/.ssh/id_ed25519",
    "ROUTER_SSH_PWD": "",
    "LAN_BRIDGE": "br-lan",
    "ITV_BRIDGE": "br-itv",
    "ITV_IFACE": "itv",
    "ITV_TABLE": "100",
    "CAPTURE_BRIDGE": "br-capture",
}


def parse_env_file(path):
    """解析 KEY=VALUE 形式的 .env（忽略空行、# 注释与可选引号）。"""
    out = {}
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            out[k.strip()] = v
    return out


def load_settings(env_path=None):
    """合并默认值、进程环境变量与 env 文件，返回配置 dict。"""
    cfg = dict(DEFAULTS)
    for k in DEFAULTS:
        if os.environ.get(k):
            cfg[k] = os.environ[k]
    if env_path:
        if not os.path.isfile(env_path):
            raise SystemExit(f"[config] 找不到配置文件: {env_path}（可从 config/capture.env.example 复制）")
        cfg.update(parse_env_file(env_path))
    try:
        cfg["ROUTER_SSH_PORT"] = int(cfg["ROUTER_SSH_PORT"] or 22)
    except ValueError:
        raise SystemExit("[config] ROUTER_SSH_PORT 必须是整数")
    key = cfg.get("ROUTER_SSH_KEY") or ""
    cfg["ROUTER_SSH_KEY"] = os.path.expanduser(key) if key else ""
    return cfg


def connect(cfg, timeout=10):
    """按“公钥优先、密码兜底”建立 SSH 连接，返回 paramiko.SSHClient。"""
    host = cfg["ROUTER_HOST"]
    user = cfg["ROUTER_SSH_USER"]
    port = cfg.get("ROUTER_SSH_PORT", 22)
    key = cfg.get("ROUTER_SSH_KEY") or ""
    pwd = cfg.get("ROUTER_SSH_PWD") or ""

    last = None
    if key and os.path.isfile(key):
        try:
            c = paramiko.SSHClient()
            c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            c.connect(host, port=port, username=user, key_filename=key, timeout=timeout,
                      banner_timeout=timeout, auth_timeout=timeout,
                      look_for_keys=False, allow_agent=False)
            return c
        except paramiko.AuthenticationException as e:
            last = e
    if not pwd:
        raise RuntimeError(
            "SSH 认证失败：密钥不可用或不存在（%s），且未配置 ROUTER_SSH_PWD；原因为 %r"
            % (key or "ROUTER_SSH_KEY 为空", last))
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        c.connect(host, port=port, username=user, password=pwd, timeout=timeout,
                  banner_timeout=timeout, auth_timeout=timeout,
                  look_for_keys=False, allow_agent=False)
    except paramiko.AuthenticationException:
        raise RuntimeError("SSH 认证失败：密钥与密码都不可用（%r）" % (last or "no key"))
    return c


def run(cfg, cmd, timeout=60):
    """在路由器上执行命令，返回 (rc, stdout, stderr)，均为 str。"""
    c = connect(cfg)
    try:
        _, stdout, stderr = c.exec_command(cmd, timeout=timeout)
        out = stdout.read().decode("utf-8", "ignore")
        err = stderr.read().decode("utf-8", "ignore")
        rc = stdout.channel.recv_exit_status()
        return rc, out, err
    finally:
        c.close()


def run_bytes(cfg, cmd, timeout=90):
    """同 run，但返回 stdout 原始 bytes（用于 gzip 压缩流等二进制内容）。"""
    c = connect(cfg)
    try:
        _, stdout, _ = c.exec_command(cmd, timeout=timeout)
        data = stdout.read()
        stdout.channel.recv_exit_status()
        return data
    finally:
        c.close()

"""出站推送 URL 防护：阻断 SSRF（私网/回环/链路本地 + 可选域名白名单）。"""
from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urlparse

# 明确拒绝的地址集合
_BLOCKED_V4 = [
    ipaddress.ip_network(n) for n in (
        "0.0.0.0/8", "10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16",
        "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "224.0.0.0/4",
        "240.0.0.0/4", "255.255.255.255/32",
    )
]
_BLOCKED_V6 = [
    ipaddress.ip_network(n) for n in (
        "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8",
    )
]


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
        return True
    nets = _BLOCKED_V4 if ip.version == 4 else _BLOCKED_V6
    return any(ip in net for net in nets)


def _host_is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except Exception:
        return False


def _resolved_ips(host: str) -> list | None:
    """解析主机名。返回 IP 列表；DNS 完全失败返回 None（与「解析到空」区分）。"""
    host = host.strip("[]")
    try:
        ipaddress.ip_address(host)
        return [ipaddress.ip_address(host)]
    except Exception:
        pass
    ips = []
    try:
        old = socket.getdefaulttimeout()
        socket.setdefaulttimeout(3)
        try:
            # getaddrinfo 返回 5 元组 (family, type, proto, canonname, sockaddr)
            for family, _type, _proto, _canon, sockaddr in socket.getaddrinfo(host, None):
                try:
                    ips.append(ipaddress.ip_address(sockaddr[0]))
                except Exception:
                    continue
        finally:
            socket.setdefaulttimeout(old)
    except Exception:
        return None
    return ips


def allowed_push_hosts() -> set[str] | None:
    """环境变量 EEW_PUSH_URL_HOSTS（逗号分隔）。空 = 不限制域名，仅做地址族/私网拦截。"""
    raw = (os.environ.get("EEW_PUSH_URL_HOSTS") or "").strip()
    if not raw:
        return None
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def validate_push_url(url: str, resolve: bool = False) -> tuple[bool, str]:
    """校验 Bark/推送基地址。返回 (ok, reason)。

    resolve=False（保存时）：只做 scheme / 用户信息 / 字面量私网 IP 检查，
    避免 DNS 暂时不可用导致合法地址无法保存。
    resolve=True（发推送时）：额外解析域名并拒绝私网解析结果，防 SSRF/DNS rebinding。
    """
    url = (url or "").strip()
    if not url:
        return True, ""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "仅支持 http(s) 推送地址"
    if parsed.scheme != "https" and os.environ.get("EEW_ALLOW_HTTP_PUSH", "0") != "1":
        return False, "推送地址必须为 https（如需 http 请设置 EEW_ALLOW_HTTP_PUSH=1）"
    if not parsed.hostname:
        return False, "推送地址缺少主机名"
    host = parsed.hostname.lower()
    if parsed.username or parsed.password:
        return False, "推送地址不得包含用户信息"
    allow = allowed_push_hosts()
    if allow is not None and host not in allow:
        return False, "推送地址域名不在白名单内"
    if _host_is_ip_literal(host):
        ip = ipaddress.ip_address(host.strip("[]"))
        if _is_blocked_ip(ip):
            return False, "禁止指向内网/回环地址"
        return True, ""
    if not resolve:
        return True, ""
    ips = _resolved_ips(host)
    if ips is None:
        # DNS 暂时不可用：不在此处否决。真正推送会走 HTTP，失败原因更准确；
        # 且 DNS 失败无法解析出内网地址，不存在 SSRF 风险。
        return True, ""
    for ip in ips:
        if _is_blocked_ip(ip):
            return False, "禁止指向内网/回环地址"
    return True, ""


def validate_panel_url(url: str) -> tuple[bool, str]:
    """详情页地址：允许空；非空时必须是 http(s) 且不得指向明显私网。"""
    url = (url or "").strip()
    if not url:
        return True, ""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "详情页地址仅支持 http(s)"
    if not parsed.hostname:
        return False, "详情页地址缺少主机名"
    host = parsed.hostname.lower()
    if _host_is_ip_literal(host):
        ip = ipaddress.ip_address(host.strip("[]"))
        if _is_blocked_ip(ip):
            return False, "详情页地址不得指向内网/回环"
    return True, ""

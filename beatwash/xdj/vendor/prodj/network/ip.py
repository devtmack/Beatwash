from ipaddress import IPv4Address, IPv4Network
import logging
import socket

import psutil


def interfaces():
  """(iface, ip, netmask, mac) for every interface with an IPv4 address and a MAC."""
  out = []
  for iface, addrs in psutil.net_if_addrs().items():
    macs = [a.address for a in addrs if a.family == psutil.AF_LINK and a.address]
    if not macs:
      continue
    mac = macs[0].replace("-", ":").lower()
    for a in addrs:
      if a.family == socket.AF_INET and a.address and a.netmask and not a.address.startswith("127."):
        out.append((iface, a.address, a.netmask, mac))
  return out


def guess_own_iface(match_ips):
  if len(match_ips) == 0:
    return None
  for iface, ip, mask, mac in interfaces():
    net = IPv4Network(ip + "/" + mask, strict=False)
    if any([IPv4Address(x) in net for x in match_ips]):
      return iface, ip, mask, mac
  logging.warning("No local interface shares a network with %s", match_ips)
  return None

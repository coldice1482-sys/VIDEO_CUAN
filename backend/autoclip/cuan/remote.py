"""Reach the app from your phone without exposing it to the internet.

The app has no login. Binding it to 0.0.0.0 would let anyone on the same Wi-Fi
(or worse, anyone if a router port is forwarded) use it. Tailscale gives every
device you own a private 100.x.y.z address; binding only to that address means
only devices signed in to *your* tailnet can connect.
"""

from __future__ import annotations

import ipaddress
import shutil
import subprocess


class TailscaleError(RuntimeError):
    pass


def tailscale_ipv4(binary: str = "tailscale") -> str:
    """Return this machine's Tailscale IPv4 address (100.64.0.0/10)."""
    exe = shutil.which(binary)
    if exe is None:
        raise TailscaleError(
            "Tailscale tidak ditemukan. Install dari tailscale.com/download lalu login."
        )
    try:
        out = subprocess.run(
            [exe, "ip", "-4"], capture_output=True, text=True, check=True, timeout=10
        ).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise TailscaleError(
            "Tailscale belum tersambung. Buka aplikasi Tailscale dan login dulu."
        ) from exc
    return pick_tailnet_ip(out)


def pick_tailnet_ip(output: str) -> str:
    cgnat = ipaddress.ip_network("100.64.0.0/10")
    for line in output.split():
        try:
            ip = ipaddress.ip_address(line.strip())
        except ValueError:
            continue
        if ip.version == 4 and ip in cgnat:
            return str(ip)
    raise TailscaleError("Tidak menemukan alamat Tailscale (100.x.y.z) di komputer ini.")

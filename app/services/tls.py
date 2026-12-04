"""The certificates an https request out of this server is checked against.

Python's `ssl` looks for its certificate authorities where the OpenSSL it
was built with keeps them, a path on the machine that built it. From source
with Homebrew's Python, in the container and on Windows (which reads the
system's own store) that path is right. In the frozen desktop server it is
not: it names a folder on the build machine, so the server holds no
certificate authority at all and every https request fails with
CERTIFICATE_VERIFY_FAILED. The python.org installer for macOS has the same
gap until "Install Certificates" is run.

So when the default finds nothing, the system's own bundle is read instead:
the file macOS keeps up to date with its updates, or the one a Linux
distribution's ca-certificates package writes. No bundle of our own is
carried, which means none goes stale, and no package is added for it.

`SSL_CERT_FILE` and `SSL_CERT_DIR` still win when they lead somewhere.
"""

from __future__ import annotations

import functools
import logging
import os
import ssl
from dataclasses import dataclass

log = logging.getLogger("zakvaska.tls")

#: Where systems keep the certificate authorities they trust, as one file.
#: macOS (and Alpine) first, then Debian/Ubuntu/Raspberry Pi OS, then the
#: Red Hat family, then SUSE.
SYSTEM_BUNDLES = (
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
)


@dataclass(frozen=True)
class Roots:
    context: ssl.SSLContext
    count: int
    #: "default" for Python's own place (or the system store on Windows),
    #: else the bundle file that was read, else "" for nothing at all.
    source: str


def _authorities(context: ssl.SSLContext) -> int:
    return context.cert_store_stats().get("x509_ca", 0)


def build(bundles: tuple[str, ...] | None = None) -> Roots:
    """A verifying client context, and where its authorities came from."""
    if bundles is None:
        bundles = SYSTEM_BUNDLES
    context = ssl.create_default_context()
    if _authorities(context):
        return Roots(context, _authorities(context), "default")
    for path in bundles:
        if not os.path.isfile(path):
            continue
        try:
            context.load_verify_locations(cafile=path)
        except (OSError, ssl.SSLError):
            continue
        if _authorities(context):
            return Roots(context, _authorities(context), path)
    return Roots(context, 0, "")


@functools.cache
def roots() -> Roots:
    found = build()
    if not found.count:
        log.warning(
            "no certificate authorities found: https requests out of this "
            "server will fail (set SSL_CERT_FILE to a CA bundle)"
        )
    return found


def context() -> ssl.SSLContext | None:
    """The context to hand `urlopen`. None, which is urllib's own default,
    only if building one failed outright: a request is never the worse for
    asking."""
    try:
        return roots().context
    except Exception:  # noqa: BLE001 - never in the way of a request
        log.exception("could not set up TLS; using Python's default")
        return None

import ipaddress

from fastapi import Request
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.core.config import IS_PRODUCTION


def _valid_ip(value: str | None) -> str | None:
    candidate = (value or "").strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


# The rate-limit key for a request whose address cannot be trusted (A-020,
# Phase 3). Everyone without a trustworthy address shares this one bucket, so
# a made-up header never earns a caller a fresh allowance.
UNIDENTIFIED_CLIENT_KEY = "address:unidentified"


def trusted_client_address(request: Request) -> str | None:
    """The address of the person making the request, or None when it cannot
    be trusted.

    Render's front door is Cloudflare, which writes the address that connected
    to it into CF-Connecting-IP, replacing any value a client sent. That is the
    only address a caller cannot choose, so it is the only one used, on every
    host (A-020, Phase 3, 3 Dec 2026).

    X-Forwarded-For is never read: Render keeps whatever a caller put at the
    front of it. Nor, in production, is the connection address: the server
    (uvicorn behind gunicorn on Render) rewrites it from that same
    X-Forwarded-For header, so it can be made up too.

    Through Vercel's old /api rewrite, CF-Connecting-IP is Vercel's server, so
    everyone on that route shares its address. No browser uses that route since
    #213: every call goes straight to api.krama.zetta-metrics.com.

    Outside production (local development and tests), with no CF-Connecting-IP,
    the connection address is used.
    """
    from_cloudflare = _valid_ip(request.headers.get("cf-connecting-ip"))
    if from_cloudflare:
        return from_cloudflare
    if IS_PRODUCTION:
        return None
    return get_remote_address(request)


def address_key(address: str | None) -> str:
    """What a limit counts against for an address (R3-6, 4 Dec 2026).

    An IPv4 address is itself. An IPv6 address is its /64 network: one home
    or phone connection is given a whole /64 and can pick a new address in it
    for every request, so counting each address gave it a fresh allowance
    every time. An IPv4 address written in IPv6 form (::ffff:1.2.3.4) counts
    as the IPv4 address it is. No trusted address shares one bucket."""
    if not address:
        return UNIDENTIFIED_CLIENT_KEY
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return UNIDENTIFIED_CLIENT_KEY
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.IPv6Network((parsed, 64), strict=False))
    return str(parsed)


def get_real_client_ip(request: Request) -> str:
    """Rate-limit key by address: the trusted address (an IPv6 one by its /64,
    address_key), or one shared bucket when there is none (see
    trusted_client_address)."""
    return address_key(trusted_client_address(request))


def account_or_ip_key(request: Request) -> str:
    """Rate-limit key for a request: the signed-in account when there is one,
    otherwise the address.

    The address is the wrong key for anything a signed-in person does. A
    classroom is thirty or forty students behind one school connection, and
    every page they open makes several requests: at 200 a minute per
    address, a class opening its practice at the start of a period would be
    refused as "too many attempts" while each child had made a handful
    (#213). Per account, 200 a minute is far more than one person uses.

    The account is read from a token whose signature verifies, so a caller
    cannot mint a fresh allowance by sending made-up cookies; without a
    valid token the address is the key, as before.
    """
    # Imported here: security and cookies import config, and this module is
    # imported by main.py before the routes are.
    from app.core.cookies import read_session_token
    from app.core.security import decode_token

    token = None
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        token = read_session_token(request)
    payload = decode_token(token) if token else None
    subject = payload.get("sub") if payload and not payload.get("purpose") else None
    return f"account:{subject}" if subject else get_real_client_ip(request)


limiter = Limiter(key_func=account_or_ip_key, default_limits=["200/minute"])

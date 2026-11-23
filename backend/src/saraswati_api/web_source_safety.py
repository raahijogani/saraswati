"""Transport-neutral network safety policy boundary for web-source retrieval.

This module provides an immutable, lexical-only network safety policy and decision
boundary for validating candidate HTTPS URLs and redirect targets prior to remote retrieval.

Guarantees & Constraints:
- Pure lexical evaluation: Does NOT resolve DNS, perform socket I/O, connect to remote hosts,
  or evaluate TLS certificates.
- This module does NOT prove remote server identity or authenticate content.
- Strict canonical HTTPS (port 443 only). Rejects loopback, link-local, private, multicast,
  unspecified, reserved, local/special-use hostnames, userinfo, non-HTTPS schemes, non-443 ports,
  malformed IPv4/IPv6/IDN forms, controls, whitespace, and backslashes.
- Bounded redirect-chain validation with configurable max hops, cycle detection, and origin/host
  policy enforcement without network I/O.
- Immutable, slotted data records with sanitized errors and cause suppression.
"""

from __future__ import annotations

import codecs
from dataclasses import dataclass
import ipaddress
import re
from string import hexdigits
from typing import Final, Sequence
from urllib.parse import urljoin, urlsplit

WEB_SOURCE_SAFETY_ERROR_MESSAGE: Final[str] = "Web source safety check failed"

_LABEL_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\Z"
)

# Denylist for special-use, local, and reserved top-level domain labels (RFC 6761, 6762, 7686, 8375).
_DENYLIST_FINAL_LABELS: Final[frozenset[str]] = frozenset(
    {
        "arpa",
        "corp",
        "example",
        "home",
        "internal",
        "intranet",
        "invalid",
        "lan",
        "local",
        "localdomain",
        "localhost",
        "onion",
        "private",
        "test",
    }
)

# Labels that are prohibited in any position within a hostname.
_DISALLOWED_ANYWHERE_LABELS: Final[frozenset[str]] = frozenset(
    {"invalid", "localhost"}
)

__all__ = [
    "WEB_SOURCE_SAFETY_ERROR_MESSAGE",
    "WebSourceSafetyDecision",
    "WebSourceSafetyError",
    "WebSourceSafetyPolicy",
    "canonicalize_and_validate_url",
    "validate_redirect_chain",
    "validate_web_url",
]


class WebSourceSafetyError(ValueError):
    """Raised when web source safety validation or policy check fails.

    This exception enforces a constant, sanitized message to prevent leaking
    sensitive URLs, parameters, IP addresses, or internal failure diagnostics.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(WEB_SOURCE_SAFETY_ERROR_MESSAGE)

    def __str__(self) -> str:
        return WEB_SOURCE_SAFETY_ERROR_MESSAGE

    def __repr__(self) -> str:
        return f"WebSourceSafetyError({WEB_SOURCE_SAFETY_ERROR_MESSAGE!r})"


def _is_disallowed_ipv4(ip: ipaddress.IPv4Address) -> bool:
    """Return True if IPv4 address is in a non-public, reserved, or special-use range."""
    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
        or not ip.is_global
    ):
        return True
    # 0.0.0.0/8 (RFC 1122 'this network')
    if (int(ip) >> 24) == 0:
        return True
    return False


def _is_disallowed_ipv6(ip: ipaddress.IPv6Address) -> bool:
    """Return True if IPv6 address is in a non-public, reserved, or special-use range."""
    if (
        ip.is_loopback
        or ip.is_unspecified
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_private
        or ip.is_reserved
        or not ip.is_global
    ):
        return True

    # IPv4-mapped IPv6: ::ffff:0:0/96
    if ip.ipv4_mapped is not None:
        if _is_disallowed_ipv4(ip.ipv4_mapped):
            return True

    int_ip = int(ip)

    # IPv4-compatible IPv6 (deprecated): ::/96 (except ::0 and ::1 checked above)
    if (int_ip >> 32) == 0:
        v4_compat = ipaddress.IPv4Address(int_ip & 0xFFFFFFFF)
        if _is_disallowed_ipv4(v4_compat):
            return True

    # NAT64 well-known prefix: 64:ff9b::/96
    if (int_ip >> 32) == 0x0064FF9B0000000000000000:
        v4_nat64 = ipaddress.IPv4Address(int_ip & 0xFFFFFFFF)
        if _is_disallowed_ipv4(v4_nat64):
            return True

    # 6to4 prefix: 2002::/16 (embeds IPv4 in bits 16..47)
    if (int_ip >> 112) == 0x2002:
        embedded_v4_int = (int_ip >> 80) & 0xFFFFFFFF
        v4_6to4 = ipaddress.IPv4Address(embedded_v4_int)
        if _is_disallowed_ipv4(v4_6to4):
            return True

    # Documentation prefix: 2001:db8::/32
    if (int_ip >> 96) == 0x20010DB8:
        return True

    # Discard prefix: 100::/64 (RFC 6666)
    if (int_ip >> 64) == 0x0100000000000000:
        return True

    return False


def _validate_ipv4(host: str) -> str:
    """Validate standard 4-octet decimal IPv4 address lexically."""
    parts = host.split(".")
    if len(parts) != 4:
        raise WebSourceSafetyError()

    for part in parts:
        if not part or not part.isdigit():
            raise WebSourceSafetyError()
        # Reject octal notation or non-canonical forms with leading zeros (e.g. "01", "001")
        if len(part) > 1 and part.startswith("0"):
            raise WebSourceSafetyError()
        val = int(part)
        if val < 0 or val > 255:
            raise WebSourceSafetyError()

    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        raise WebSourceSafetyError()

    if _is_disallowed_ipv4(ip):
        raise WebSourceSafetyError()

    return str(ip)


def _validate_ipv6(raw_ipv6_inside_brackets: str) -> str:
    """Validate IPv6 address lexically from within bracket notation."""
    if not raw_ipv6_inside_brackets:
        raise WebSourceSafetyError()

    # Reject scope IDs/zone identifiers (%eth0, %1, etc.)
    if "%" in raw_ipv6_inside_brackets:
        raise WebSourceSafetyError()

    try:
        ip = ipaddress.IPv6Address(raw_ipv6_inside_brackets)
    except ValueError:
        raise WebSourceSafetyError()

    if _is_disallowed_ipv6(ip):
        raise WebSourceSafetyError()

    return f"[{ip.compressed}]"


def _validate_idn_label(label: str, is_final: bool) -> None:
    """Validate Punycode ACE label starting with xn--."""
    if len(label) <= 4:
        raise WebSourceSafetyError()

    puny_part = label[4:]
    try:
        decoded = codecs.decode(puny_part.encode("ascii"), "punycode")
    except (UnicodeError, ValueError):
        raise WebSourceSafetyError()

    if not decoded:
        raise WebSourceSafetyError()

    for ch in decoded:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            raise WebSourceSafetyError()
        if ch.isspace():
            raise WebSourceSafetyError()
        # Prohibit embedded label separators or fullwidth variants
        if ch in (".", "\u3002", "\uff0e", "\uff61"):
            raise WebSourceSafetyError()

    # Verify canonical punycode round-trip encoding
    try:
        reencoded = codecs.encode(decoded, "punycode").decode("ascii")
        if reencoded.lower() != puny_part.lower():
            raise WebSourceSafetyError()
    except Exception:
        raise WebSourceSafetyError()

    if is_final:
        # TLD must be alphabetic letters (RFC 1123 / ICANN rules)
        if not decoded.isalpha():
            raise WebSourceSafetyError()


def _validate_domain_host(raw_host: str) -> str:
    """Validate standard domain name syntax, bounds, labels, and denylists."""
    if not raw_host:
        raise WebSourceSafetyError()

    if len(raw_host) > 253:
        raise WebSourceSafetyError()

    if raw_host.startswith(".") or raw_host.endswith(".") or ".." in raw_host:
        raise WebSourceSafetyError()

    labels = raw_host.split(".")
    if len(labels) < 2:
        raise WebSourceSafetyError()

    for i, label in enumerate(labels):
        if not label or len(label) > 63:
            raise WebSourceSafetyError()

        if not _LABEL_RE.fullmatch(label):
            raise WebSourceSafetyError()

        lower_label = label.lower()
        if lower_label in _DISALLOWED_ANYWHERE_LABELS:
            raise WebSourceSafetyError()

        if lower_label.startswith("xn--"):
            is_final = i == len(labels) - 1
            _validate_idn_label(lower_label, is_final=is_final)

    final_label = labels[-1].lower()
    if len(final_label) < 2:
        raise WebSourceSafetyError()

    if final_label.startswith("xn--"):
        # Validated above
        pass
    else:
        # Standard ASCII TLD: must start with an ASCII letter and be purely alphabetic
        if not (final_label.isascii() and final_label.isalpha()):
            raise WebSourceSafetyError()

    if final_label in _DENYLIST_FINAL_LABELS:
        raise WebSourceSafetyError()

    return raw_host.lower()


def _validate_host(raw_host: str, allow_ip_literals: bool) -> str:
    """Validate and normalize host component as IPv6, IPv4, or domain."""
    if not raw_host:
        raise WebSourceSafetyError()

    # Case 1: IPv6 literal enclosed in [...]
    if raw_host.startswith("["):
        if not raw_host.endswith("]"):
            raise WebSourceSafetyError()
        inner = raw_host[1:-1]
        if "[" in inner or "]" in inner:
            raise WebSourceSafetyError()
        if not allow_ip_literals:
            raise WebSourceSafetyError()
        return _validate_ipv6(inner)

    if "[" in raw_host or "]" in raw_host:
        raise WebSourceSafetyError()

    labels = raw_host.split(".")

    # Case 2: Attempted IPv4 address
    # In DNS, a legal TLD cannot be all-numeric. Any host ending in all-numeric is an attempted IPv4.
    if labels[-1].isdigit():
        if not allow_ip_literals:
            raise WebSourceSafetyError()
        return _validate_ipv4(raw_host)

    # Check for malformed IPv4 attempts (e.g. 4 parts starting with digit/hex where last is not alphabetic)
    if len(labels) == 4 and (
        labels[0].isdigit() or labels[0].lower().startswith("0x")
    ):
        if not labels[-1].isalpha():
            raise WebSourceSafetyError()

    # Case 3: Domain name
    return _validate_domain_host(raw_host)


def _validate_raw_syntax(url: object) -> str:
    """Validate raw URL string syntax, ASCII bounds, control chars, and percent encoding."""
    if type(url) is not str:
        raise WebSourceSafetyError()

    url_len = len(url)
    if url_len < 1 or url_len > 2048:
        raise WebSourceSafetyError()

    for ch in url:
        code = ord(ch)
        if code < 0x21 or code > 0x7E or ch == "\\":
            raise WebSourceSafetyError()

    # Validate percent encoding triplets and forbid percent-encoded controls/backslash
    i = 0
    while i < url_len:
        if url[i] == "%":
            if i + 2 >= url_len:
                raise WebSourceSafetyError()
            d1, d2 = url[i + 1], url[i + 2]
            if d1 not in hexdigits or d2 not in hexdigits:
                raise WebSourceSafetyError()
            byte_val = int(d1 + d2, 16)
            if byte_val < 0x20 or byte_val == 0x7F or byte_val == 0x5C:
                raise WebSourceSafetyError()
            i += 3
        else:
            i += 1

    return url


def _validate_and_canonicalize(
    url: object, policy: WebSourceSafetyPolicy
) -> tuple[str, str, str]:
    """Validate raw URL against safety policy and return (canonical_url, canonical_host, origin)."""
    valid_str = _validate_raw_syntax(url)

    parsed = urlsplit(valid_str)

    if parsed.scheme.lower() != "https":
        raise WebSourceSafetyError()

    raw_authority = parsed.netloc
    if not raw_authority:
        raise WebSourceSafetyError()

    if "@" in raw_authority:
        raise WebSourceSafetyError()

    if raw_authority.startswith("["):
        closing_bracket = raw_authority.find("]")
        if closing_bracket == -1:
            raise WebSourceSafetyError()
        raw_host = raw_authority[: closing_bracket + 1]
        remainder = raw_authority[closing_bracket + 1 :]
        if remainder:
            if not remainder.startswith(":") or remainder.count(":") != 1:
                raise WebSourceSafetyError()
            port_str = remainder[1:]
            if port_str != "443":
                raise WebSourceSafetyError()
    else:
        if ":" in raw_authority:
            if raw_authority.count(":") != 1:
                raise WebSourceSafetyError()
            raw_host, port_str = raw_authority.split(":", 1)
            if port_str != "443":
                raise WebSourceSafetyError()
        else:
            raw_host = raw_authority

    norm_host = _validate_host(
        raw_host, allow_ip_literals=policy.allow_ip_literals
    )

    raw_path = parsed.path
    norm_path = raw_path if raw_path else "/"
    if not norm_path.startswith("/"):
        norm_path = "/" + norm_path

    norm_url = f"https://{norm_host}{norm_path}"
    if "?" in valid_str.partition("#")[0]:
        norm_url += f"?{parsed.query}"

    origin = f"https://{norm_host}"
    return norm_url, norm_host, origin


@dataclass(frozen=True, slots=True, repr=False)
class WebSourceSafetyPolicy:
    """Configuration policy for web source retrieval safety checks.

    Parameters:
        max_redirect_hops: Maximum permitted redirect hops (0..20, default 5).
        require_same_origin: If True, all redirect targets must share the exact
            origin (https://<host>) of the original URL (default True).
        require_same_host: If True, all redirect targets must share the exact
            canonical host of the original URL (default True).
        allow_ip_literals: If True, globally-routable public IP addresses are permitted;
            if False, all IP literal addresses are rejected (default True).
        allowed_hosts: Optional tuple of permitted lowercase canonical hostnames.
    """

    max_redirect_hops: int = 5
    require_same_origin: bool = True
    require_same_host: bool = True
    allow_ip_literals: bool = True
    allowed_hosts: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        try:
            if (
                type(self.max_redirect_hops) is not int
                or self.max_redirect_hops < 0
                or self.max_redirect_hops > 20
            ):
                raise WebSourceSafetyError()
            if type(self.require_same_origin) is not bool:
                raise WebSourceSafetyError()
            if type(self.require_same_host) is not bool:
                raise WebSourceSafetyError()
            if type(self.allow_ip_literals) is not bool:
                raise WebSourceSafetyError()

            if self.allowed_hosts is not None:
                if not isinstance(self.allowed_hosts, (tuple, list)):
                    raise WebSourceSafetyError()
                norm_hosts: list[str] = []
                for h in self.allowed_hosts:
                    if type(h) is not str or not h:
                        raise WebSourceSafetyError()
                    norm_hosts.append(h.lower())
                object.__setattr__(self, "allowed_hosts", tuple(norm_hosts))
        except Exception:
            raise WebSourceSafetyError() from None

    def validate_url(self, url: str) -> WebSourceSafetyDecision:
        """Validate a single URL using this policy."""
        return validate_redirect_chain(url, redirect_targets=(), policy=self)

    def validate_redirect_chain(
        self,
        original_url: str,
        redirect_targets: Sequence[str] = (),
    ) -> WebSourceSafetyDecision:
        """Validate a redirect chain using this policy."""
        return validate_redirect_chain(
            original_url, redirect_targets=redirect_targets, policy=self
        )

    def __repr__(self) -> str:
        return "WebSourceSafetyPolicy()"

    def __str__(self) -> str:
        return "WebSourceSafetyPolicy()"


@dataclass(frozen=True, slots=True, repr=False)
class WebSourceSafetyDecision:
    """Normalized lexical network safety decision record.

    Records lexical safety policy compliance for a candidate URL or redirect chain.
    Preserves provenance of the initial original URL versus effective redirect target.

    Note: This is a pure lexical policy evaluation and does NOT certify DNS identity,
    TLS trust, remote authenticity, or server content. No caller-supplied authenticity
    claims are accepted.
    """

    original_url: str
    target_url: str
    canonical_host: str
    origin: str
    redirect_hops: int
    redirect_chain: tuple[str, ...]

    def __post_init__(self) -> None:
        try:
            if type(self.original_url) is not str or not self.original_url:
                raise WebSourceSafetyError()
            if type(self.target_url) is not str or not self.target_url:
                raise WebSourceSafetyError()
            if type(self.canonical_host) is not str or not self.canonical_host:
                raise WebSourceSafetyError()
            if type(self.origin) is not str or not self.origin:
                raise WebSourceSafetyError()
            if type(self.redirect_hops) is not int or self.redirect_hops < 0:
                raise WebSourceSafetyError()
            if (
                not isinstance(self.redirect_chain, tuple)
                or not self.redirect_chain
            ):
                raise WebSourceSafetyError()
            if self.redirect_hops != len(self.redirect_chain) - 1:
                raise WebSourceSafetyError()
            if self.redirect_chain[0] != self.original_url:
                raise WebSourceSafetyError()
            if self.redirect_chain[-1] != self.target_url:
                raise WebSourceSafetyError()
        except Exception:
            raise WebSourceSafetyError() from None

    @property
    def is_redirected(self) -> bool:
        """Return True if the effective target URL was reached via one or more redirects."""
        return self.redirect_hops > 0

    def __repr__(self) -> str:
        return "WebSourceSafetyDecision()"

    def __str__(self) -> str:
        return "WebSourceSafetyDecision()"


def canonicalize_and_validate_url(
    url: str,
    policy: WebSourceSafetyPolicy | None = None,
) -> str:
    """Lexically validate and canonicalize a single candidate HTTPS URL.

    Parameters:
        url: Candidate HTTPS URL string.
        policy: Optional WebSourceSafetyPolicy instance (default: standard policy).

    Returns:
        The canonical normalized HTTPS URL string.

    Raises:
        WebSourceSafetyError: If the URL violates any lexical safety rule or policy.
    """
    active_policy = policy if policy is not None else WebSourceSafetyPolicy()
    if type(active_policy) is not WebSourceSafetyPolicy:
        raise WebSourceSafetyError()
    try:
        norm_url, _, _ = _validate_and_canonicalize(url, active_policy)
        return norm_url
    except Exception:
        raise WebSourceSafetyError() from None


def validate_web_url(
    url: str,
    policy: WebSourceSafetyPolicy | None = None,
) -> WebSourceSafetyDecision:
    """Validate a candidate web URL against the network safety policy without redirects.

    Parameters:
        url: Candidate HTTPS URL string.
        policy: Optional WebSourceSafetyPolicy instance.

    Returns:
        A WebSourceSafetyDecision record for the validated URL.

    Raises:
        WebSourceSafetyError: If validation fails.
    """
    return validate_redirect_chain(url, redirect_targets=(), policy=policy)


def validate_redirect_chain(
    original_url: str,
    redirect_targets: Sequence[str] = (),
    policy: WebSourceSafetyPolicy | None = None,
) -> WebSourceSafetyDecision:
    """Validate an initial URL and its sequence of redirect targets without network I/O.

    Parameters:
        original_url: Initial candidate HTTPS URL string.
        redirect_targets: Sequence of relative or absolute redirect target strings.
        policy: Optional WebSourceSafetyPolicy instance.

    Returns:
        A WebSourceSafetyDecision recording original and effective targets, hop count, and full chain.

    Raises:
        WebSourceSafetyError: If any URL in the chain violates policy, if hop bounds are exceeded,
            if redirect cycles are detected, or if origin/host policies are violated.
    """
    active_policy = policy if policy is not None else WebSourceSafetyPolicy()
    if type(active_policy) is not WebSourceSafetyPolicy:
        raise WebSourceSafetyError()

    if not isinstance(redirect_targets, (list, tuple)):
        raise WebSourceSafetyError()

    try:
        canonical_orig, orig_host, orig_origin = _validate_and_canonicalize(
            original_url, active_policy
        )

        if active_policy.allowed_hosts is not None:
            if orig_host not in active_policy.allowed_hosts:
                raise WebSourceSafetyError()

        num_hops = len(redirect_targets)
        if num_hops > active_policy.max_redirect_hops:
            raise WebSourceSafetyError()

        chain: list[str] = [canonical_orig]
        seen_canonical: set[str] = {canonical_orig}
        current_canonical = canonical_orig

        for target in redirect_targets:
            if type(target) is not str:
                raise WebSourceSafetyError()
            _validate_raw_syntax(target)
            resolved = urljoin(current_canonical, target)
            canonical_target, target_host, target_origin = (
                _validate_and_canonicalize(resolved, active_policy)
            )

            # Cycle detection
            if canonical_target in seen_canonical:
                raise WebSourceSafetyError()

            # Origin policy enforcement
            if (
                active_policy.require_same_origin
                and target_origin != orig_origin
            ):
                raise WebSourceSafetyError()

            # Host policy enforcement
            if active_policy.require_same_host and target_host != orig_host:
                raise WebSourceSafetyError()

            # Allowed hosts policy
            if active_policy.allowed_hosts is not None:
                if target_host not in active_policy.allowed_hosts:
                    raise WebSourceSafetyError()

            chain.append(canonical_target)
            seen_canonical.add(canonical_target)
            current_canonical = canonical_target

        effective_target = chain[-1]
        _, effective_host, effective_origin = _validate_and_canonicalize(
            effective_target, active_policy
        )

        return WebSourceSafetyDecision(
            original_url=canonical_orig,
            target_url=effective_target,
            canonical_host=effective_host,
            origin=effective_origin,
            redirect_hops=num_hops,
            redirect_chain=tuple(chain),
        )
    except Exception:
        raise WebSourceSafetyError() from None

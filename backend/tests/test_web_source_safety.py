"""Focused unit tests for saraswati_api.web_source_safety.

Verifies:
- Public API exports, dataclass shape, and immutability.
- Strict lexical validation without network I/O or DNS resolution.
- Canonical HTTPS URL validation and normalization (port 443 only).
- All private, loopback, link-local, multicast, unspecified, and reserved address classes.
- IPv4-mapped, IPv4-compatible, NAT64, and 6to4 embedded address forms.
- Special-use, local, and denylisted domain names.
- Malformed IPv4, IPv6, IDN Punycode, scheme, authority, and control character inputs.
- Bounded redirect-chain validation with max hops, cycle detection, and origin/host policy.
- Provenance preservation of original vs target URL without caller-supplied authenticity.
- Redaction and canary sanitization in str, repr, and exception tracebacks.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError, is_dataclass
import socket
import traceback
from typing import Final

import pytest

import saraswati_api.web_source_safety as safety_mod
from saraswati_api.web_source_safety import (
    WEB_SOURCE_SAFETY_ERROR_MESSAGE,
    WebSourceSafetyDecision,
    WebSourceSafetyError,
    WebSourceSafetyPolicy,
    canonicalize_and_validate_url,
    validate_redirect_chain,
    validate_web_url,
)


class DummyStr(str):
    """Subclass of str to verify exact type checks."""


# Fixture to guarantee NO network or DNS calls occur in pure lexical safety boundary
@pytest.fixture(autouse=True)
def forbid_network_and_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def network_blocked(*args: object, **kwargs: object) -> None:
        raise AssertionError("Unexpected network/DNS access attempted in pure lexical safety module!")

    monkeypatch.setattr("socket.getaddrinfo", network_blocked)
    monkeypatch.setattr("socket.gethostbyname", network_blocked)
    monkeypatch.setattr("socket.gethostbyname_ex", network_blocked)
    monkeypatch.setattr("socket.getnameinfo", network_blocked)
    monkeypatch.setattr("socket.socket", network_blocked)


# =============================================================================
# 1. API Shape, Exports, and Immutability
# =============================================================================


def test_public_api_exports_and_dataclass_shape() -> None:
    """Verify exact public exports and dataclass definitions."""
    assert sorted(safety_mod.__all__) == sorted(
        [
            "WEB_SOURCE_SAFETY_ERROR_MESSAGE",
            "WebSourceSafetyDecision",
            "WebSourceSafetyError",
            "WebSourceSafetyPolicy",
            "canonicalize_and_validate_url",
            "validate_redirect_chain",
            "validate_web_url",
        ]
    )
    assert issubclass(WebSourceSafetyError, ValueError)
    assert is_dataclass(WebSourceSafetyPolicy)
    assert is_dataclass(WebSourceSafetyDecision)


def test_immutability_and_slotting() -> None:
    """Verify policy and decision objects are frozen and slotted."""
    policy = WebSourceSafetyPolicy()
    assert not hasattr(policy, "__dict__")
    with pytest.raises(FrozenInstanceError):
        policy.max_redirect_hops = 10  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        del policy.max_redirect_hops  # type: ignore[misc]
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        policy.arbitrary_attr = "injected"  # type: ignore[attr-defined]

    decision = validate_web_url("https://example.com/test")
    assert not hasattr(decision, "__dict__")
    with pytest.raises(FrozenInstanceError):
        decision.target_url = "https://example.com/mutated"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        del decision.target_url  # type: ignore[misc]
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        decision.arbitrary_attr = "injected"  # type: ignore[attr-defined]


def test_decision_rejects_caller_supplied_authenticity() -> None:
    """Verify WebSourceSafetyDecision cannot accept caller-injected authenticity fields."""
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        WebSourceSafetyDecision(  # type: ignore[call-arg]
            original_url="https://example.com/",
            target_url="https://example.com/",
            canonical_host="example.com",
            origin="https://example.com",
            redirect_hops=0,
            redirect_chain=("https://example.com/",),
            is_authentic=True,  # type: ignore[call-arg]
        )


# =============================================================================
# 2. Sanitization, Canaries, and Cause Suppression
# =============================================================================


def test_repr_str_and_error_canaries() -> None:
    """Verify repr, str, and errors never echo raw URLs or sensitive tokens."""
    canary = "SUPER_SECRET_CANARY_TOKEN_998877"

    # Test error ignores arbitrary args/kwargs and redacts canary
    err = WebSourceSafetyError(canary, "extra_leak", secret=canary)
    assert str(err) == WEB_SOURCE_SAFETY_ERROR_MESSAGE
    assert repr(err) == f"WebSourceSafetyError('{WEB_SOURCE_SAFETY_ERROR_MESSAGE}')"
    assert err.args == (WEB_SOURCE_SAFETY_ERROR_MESSAGE,)
    assert canary not in str(err)
    assert canary not in repr(err)

    formatted_trace = "".join(traceback.format_exception(err))
    assert canary not in formatted_trace

    # Test decision object repr/str redacts URL query canary
    decision = validate_web_url(f"https://example.com/search?token={canary}")
    assert repr(decision) == "WebSourceSafetyDecision()"
    assert str(decision) == "WebSourceSafetyDecision()"
    assert canary not in repr(decision)
    assert canary not in str(decision)

    # Test policy repr/str
    policy = WebSourceSafetyPolicy()
    assert repr(policy) == "WebSourceSafetyPolicy()"
    assert str(policy) == "WebSourceSafetyPolicy()"


def test_error_cause_and_context_suppression() -> None:
    """Verify exceptions raised during validation suppress __cause__ and __context__."""
    with pytest.raises(WebSourceSafetyError) as exc_info:
        validate_web_url("https://127.0.0.1/sensitive")

    err = exc_info.value
    assert err.__cause__ is None
    assert err.__suppress_context__ is True
    assert str(err) == WEB_SOURCE_SAFETY_ERROR_MESSAGE


# =============================================================================
# 3. Public HTTPS Candidates (Positive Tests)
# =============================================================================


def test_public_domain_canonicalization() -> None:
    """Verify normalization of valid public domain names."""
    url = "HTTPS://Example.COM:443/Path/To/Resource?query=1&b=2#frag"
    decision = validate_web_url(url)

    expected_canonical = "https://example.com/Path/To/Resource?query=1&b=2"
    assert decision.original_url == expected_canonical
    assert decision.target_url == expected_canonical
    assert decision.canonical_host == "example.com"
    assert decision.origin == "https://example.com"
    assert decision.redirect_hops == 0
    assert decision.redirect_chain == (expected_canonical,)
    assert not decision.is_redirected

    # Root normalization
    assert canonicalize_and_validate_url("https://example.com") == "https://example.com/"
    assert canonicalize_and_validate_url("https://example.com:443") == "https://example.com/"

    # Empty query preserved
    assert canonicalize_and_validate_url("https://example.com/?") == "https://example.com/?"


def test_public_ip_literals_allowed_when_enabled() -> None:
    """Verify globally-routable public IPv4 and IPv6 literals are accepted when enabled."""
    # Public IPv4 (e.g. 93.184.216.34 - example.com, 8.8.8.8)
    dec_v4 = validate_web_url("https://93.184.216.34:443/index.html")
    assert dec_v4.canonical_host == "93.184.216.34"
    assert dec_v4.target_url == "https://93.184.216.34/index.html"
    assert dec_v4.origin == "https://93.184.216.34"

    # Public IPv6 (global unicast 2606:2800:220:1:248:1893:25c8:1946)
    dec_v6 = validate_web_url("https://[2606:2800:220:1:248:1893:25c8:1946]:443/doc")
    assert dec_v6.canonical_host == "[2606:2800:220:1:248:1893:25c8:1946]"
    assert dec_v6.target_url == "https://[2606:2800:220:1:248:1893:25c8:1946]/doc"
    assert dec_v6.origin == "https://[2606:2800:220:1:248:1893:25c8:1946]"

    # When allow_ip_literals is False, public IPs must be rejected
    policy_no_ip = WebSourceSafetyPolicy(allow_ip_literals=False)
    with pytest.raises(WebSourceSafetyError):
        validate_web_url("https://93.184.216.34/", policy=policy_no_ip)
    with pytest.raises(WebSourceSafetyError):
        validate_web_url("https://[2606:2800:220:1:248:1893:25c8:1946]/", policy=policy_no_ip)
    # Domain still works
    assert validate_web_url("https://example.com/", policy=policy_no_ip).canonical_host == "example.com"


def test_valid_punycode_idn() -> None:
    """Verify valid Punycode ACE IDN labels are accepted and canonicalized."""
    url = "https://xn--e1afmkfd.xn--p1ai/path"
    decision = validate_web_url(url)
    assert decision.canonical_host == "xn--e1afmkfd.xn--p1ai"
    assert decision.target_url == "https://xn--e1afmkfd.xn--p1ai/path"


# =============================================================================
# 4. Address Classes Rejection (Negative Tests)
# =============================================================================


@pytest.mark.parametrize(
    "ipv4_str",
    [
        # Loopback (127.0.0.0/8)
        "127.0.0.1",
        "127.0.0.2",
        "127.1.2.3",
        "127.255.255.255",
        # Private (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16)
        "10.0.0.1",
        "10.255.255.255",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.0.1",
        "192.168.1.100",
        # Link-local / Cloud metadata (169.254.0.0/16)
        "169.254.0.1",
        "169.254.169.254",
        # Multicast (224.0.0.0/4)
        "224.0.0.1",
        "239.255.255.250",
        # Unspecified / This host (0.0.0.0/8)
        "0.0.0.0",
        "0.0.0.1",
        # Reserved / Broadcast (240.0.0.0/4, 255.255.255.255)
        "240.0.0.1",
        "255.255.255.255",
        # Carrier-Grade NAT (100.64.0.0/10)
        "100.64.0.1",
        "100.127.255.255",
        # Documentation (TEST-NET-1, TEST-NET-2, TEST-NET-3)
        "192.0.2.1",
        "198.51.100.1",
        "203.0.113.1",
        # Network Benchmarking (198.18.0.0/15)
        "198.18.0.1",
        "198.19.255.255",
        # IETF Protocol Assignments (192.0.0.0/24)
        "192.0.0.1",
    ],
)
def test_all_disallowed_ipv4_classes_rejected(ipv4_str: str) -> None:
    """Verify all non-public, loopback, private, and reserved IPv4 addresses are rejected."""
    with pytest.raises(WebSourceSafetyError, match=f"^{WEB_SOURCE_SAFETY_ERROR_MESSAGE}$"):
        validate_web_url(f"https://{ipv4_str}/")


@pytest.mark.parametrize(
    "ipv6_str",
    [
        # Loopback
        "::1",
        # Unspecified
        "::",
        # Link-local
        "fe80::1",
        "fe80::200:5aee:feaa:20a2",
        # Unique Local / Private (fc00::/7)
        "fc00::1",
        "fd00::1",
        "fd12:3456:789a:1::1",
        # Multicast (ff00::/8)
        "ff02::1",
        "ff01::1",
        # Documentation (2001:db8::/32)
        "2001:db8::1",
        "2001:db8:85a3::8a2e:370:7334",
        # Discard prefix (100::/64)
        "100::1",
        # IPv4-mapped loopback, private, link-local
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "::ffff:172.16.0.1",
        "::ffff:192.168.1.1",
        "::ffff:169.254.169.254",
        # NAT64 well-known prefix (64:ff9b::/96) with private/loopback IPv4
        "64:ff9b::127.0.0.1",
        "64:ff9b::10.0.0.1",
        "64:ff9b::169.254.169.254",
        # 6to4 prefix (2002::/16) embedding private/loopback IPv4
        "2002:7f00:0001::",  # 127.0.0.1
        "2002:0a00:0001::",  # 10.0.0.1
        "2002:a9fe:a9fe::",  # 169.254.169.254
        # IPv4-compatible (deprecated ::/96)
        "::127.0.0.1",
        "::10.0.0.1",
    ],
)
def test_all_disallowed_ipv6_classes_rejected(ipv6_str: str) -> None:
    """Verify all non-public, loopback, private, link-local, and reserved IPv6 addresses are rejected."""
    with pytest.raises(WebSourceSafetyError, match=f"^{WEB_SOURCE_SAFETY_ERROR_MESSAGE}$"):
        validate_web_url(f"https://[{ipv6_str}]/")


# =============================================================================
# 5. Local, Special-Use, and Denylisted Hostnames
# =============================================================================


@pytest.mark.parametrize(
    "hostname",
    [
        # Single-label names
        "localhost",
        "intranet",
        "router",
        "metadata",
        "instance-data",
        # Denylisted / special-use TLDs (RFC 6761, 6762, 7686, 8375)
        "app.localhost",
        "service.local",
        "cluster.internal",
        "test.invalid",
        "hidden.onion",
        "mytest.test",
        "sample.example",
        "device.home",
        "vpn.corp",
        "printer.lan",
        "portal.intranet",
        "server.private",
        "gw.localdomain",
        "home.arpa",
        "1.0.0.127.in-addr.arpa",
        # Hostnames containing 'localhost' or 'invalid' anywhere as label
        "localhost.evil.com",
        "sub.localhost.org",
        "invalid.target.com",
        # Cloud metadata
        "metadata.google.internal",
    ],
)
def test_special_use_and_local_hostnames_rejected(hostname: str) -> None:
    """Verify special-use, local, and denylisted domain names are rejected."""
    with pytest.raises(WebSourceSafetyError, match=f"^{WEB_SOURCE_SAFETY_ERROR_MESSAGE}$"):
        validate_web_url(f"https://{hostname}/")


# =============================================================================
# 6. Malformed Inputs (Negative Tests)
# =============================================================================


@pytest.mark.parametrize(
    "bad_type",
    [None, 123, 45.67, ["https://example.com/"], DummyStr("https://example.com/")],
)
def test_invalid_types_rejected(bad_type: object) -> None:
    """Verify exact str type is required."""
    with pytest.raises(WebSourceSafetyError):
        validate_web_url(bad_type)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_scheme_url",
    [
        "http://example.com/",
        "ftp://example.com/",
        "file:///etc/passwd",
        "gopher://example.com/",
        "ws://example.com/",
        "wss://example.com/",
        "javascript:alert(1)",
        "data:text/html,test",
        "https:example.com",
        "https:/example.com",
        "https:///example.com",
        "https:\\example.com",
    ],
)
def test_non_https_and_malformed_schemes_rejected(bad_scheme_url: str) -> None:
    """Verify non-HTTPS and malformed scheme URLs are rejected."""
    with pytest.raises(WebSourceSafetyError):
        validate_web_url(bad_scheme_url)


@pytest.mark.parametrize(
    "bad_port_url",
    [
        "https://example.com:80/",
        "https://example.com:8080/",
        "https://example.com:8443/",
        "https://example.com:22/",
        "https://example.com:0/",
        "https://example.com:65535/",
        "https://example.com:-1/",
        "https://example.com:443a/",
        "https://example.com::443/",
        "https://example.com: 443/",
        "https://example.com:/",
        "https://[2606:2800:220:1:248:1893:25c8:1946]:80/",
        "https://[2606:2800:220:1:248:1893:25c8:1946]:8443/",
        "https://[2606:2800:220:1:248:1893:25c8:1946]:/",
    ],
)
def test_unsafe_and_non_443_ports_rejected(bad_port_url: str) -> None:
    """Verify ports other than 443 are strictly rejected."""
    with pytest.raises(WebSourceSafetyError):
        validate_web_url(bad_port_url)


@pytest.mark.parametrize(
    "userinfo_url",
    [
        "https://user@example.com/",
        "https://user:pass@example.com/",
        "https://admin%40example.com@attacker.com/",
        "https://example.com@attacker.com/",
        "https://user@[2606:2800:220:1:248:1893:25c8:1946]/",
    ],
)
def test_userinfo_rejected(userinfo_url: str) -> None:
    """Verify userinfo in authority is strictly rejected."""
    with pytest.raises(WebSourceSafetyError):
        validate_web_url(userinfo_url)


@pytest.mark.parametrize(
    "control_url",
    [
        "https://example.com/foo\x00bar",
        "https://example.com/foo\x08bar",
        "https://example.com/foo\rbar",
        "https://example.com/foo\nbar",
        "https://example.com/foo\tbar",
        "https://example.com/foo bar",
        "https://example.com/foo\x7fbar",
        "https://example.com/foo\\bar",
        "https://example.com/foo%00bar",
        "https://example.com/foo%1fbar",
        "https://example.com/foo%7fbar",
        "https://example.com/foo%5cbar",
        "https://example.com/foo%5Cbar",
        "https://example.com/foo%zzbar",
        "https://example.com/foo%1bar",
        "https://example.com/foo%",
    ],
)
def test_controls_whitespace_backslash_and_malformed_percents_rejected(control_url: str) -> None:
    """Verify control characters, whitespace, backslashes, and invalid percent triplets are rejected."""
    with pytest.raises(WebSourceSafetyError):
        validate_web_url(control_url)


@pytest.mark.parametrize(
    "malformed_ipv4_url",
    [
        # Octal notation / leading zeros
        "https://0177.0.0.1/",
        "https://127.0.0.01/",
        # Hex notation
        "https://0x7f.0.0.1/",
        "https://0x7f000001/",
        # Partial / shorthand IPv4
        "https://127.1/",
        "https://10.1/",
        "https://127.0.1/",
        # Too many parts
        "https://1.2.3.4.5/",
        # Out of bounds octets
        "https://256.0.0.1/",
        "https://1.2.3.999/",
        # Decimal integer representation
        "https://2130706433/",
        # Consecutive or extra dots
        "https://1.2..3.4/",
        "https://.1.2.3.4/",
        "https://1.2.3.4./",
    ],
)
def test_malformed_ipv4_forms_rejected(malformed_ipv4_url: str) -> None:
    """Verify non-standard, octal, hex, decimal, and shorthand IPv4 addresses are rejected."""
    with pytest.raises(WebSourceSafetyError):
        validate_web_url(malformed_ipv4_url)


@pytest.mark.parametrize(
    "malformed_ipv6_url",
    [
        # Missing brackets
        "https://2606:2800:220:1:248:1893:25c8:1946/",
        "https://::1/",
        # Unclosed brackets
        "https://[2606:2800:220:1:248:1893:25c8:1946/",
        "https://2606:2800:220:1:248:1893:25c8:1946]/",
        # Empty brackets
        "https://[]/",
        # Multiple ::
        "https://[1::2::3]/",
        # Invalid hex
        "https://[2606:2800:gggg::1]/",
        # Zone identifier / scope ID
        "https://[fe80::1%eth0]/",
        "https://[fe80::1%251]/",
        # Too many segments
        "https://[1:2:3:4:5:6:7:8:9]/",
        # Port inside brackets
        "https://[2606:2800:220:1:248:1893:25c8:1946:443]/",
    ],
)
def test_malformed_ipv6_forms_rejected(malformed_ipv6_url: str) -> None:
    """Verify unbracketed, unclosed, scoped, or malformed IPv6 literals are rejected."""
    with pytest.raises(WebSourceSafetyError):
        validate_web_url(malformed_ipv6_url)


@pytest.mark.parametrize(
    "malformed_idn_url",
    [
        # Bare prefix without punycode
        "https://xn--.com/",
        "https://xn--.org/",
        # Invalid punycode decoding
        "https://xn--0.com/",
        "https://xn--invalid_puny.com/",
        # Non-alphabetic IDN TLD
        "https://example.xn--0/",
    ],
)
def test_malformed_idn_punycode_rejected(malformed_idn_url: str) -> None:
    """Verify malformed IDN Punycode forms are rejected."""
    with pytest.raises(WebSourceSafetyError):
        validate_web_url(malformed_idn_url)


@pytest.mark.parametrize(
    "malformed_host_url",
    [
        # Hostname bounds
        f"https://{'a' * 64}.example.com/",
        f"https://{'a.' * 130}com/",
        # Hyphens and underscores
        "https://-bad.example.com/",
        "https://bad-.example.com/",
        "https://bad_label.example.com/",
        # Dot syntax
        "https://.example.com/",
        "https://example.com./",
        "https://example..com/",
    ],
)
def test_malformed_hostnames_rejected(malformed_host_url: str) -> None:
    """Verify label bounds, hyphens, underscores, and dot syntax violations are rejected."""
    with pytest.raises(WebSourceSafetyError):
        validate_web_url(malformed_host_url)


# =============================================================================
# 7. Bounded Redirect-Chain Validation (Hops, Cycles, Origin/Host Policies)
# =============================================================================


def test_redirect_chain_valid_same_origin() -> None:
    """Verify valid relative and absolute redirect hops within same origin."""
    original = "https://example.com/step1"
    targets = ["/step2", "step3", "https://example.com/step4"]

    decision = validate_redirect_chain(original, targets)
    assert decision.original_url == "https://example.com/step1"
    assert decision.target_url == "https://example.com/step4"
    assert decision.canonical_host == "example.com"
    assert decision.origin == "https://example.com"
    assert decision.redirect_hops == 3
    assert decision.redirect_chain == (
        "https://example.com/step1",
        "https://example.com/step2",
        "https://example.com/step3",
        "https://example.com/step4",
    )
    assert decision.is_redirected


def test_redirect_chain_cycle_detection() -> None:
    """Verify cycles in redirect chains are detected and rejected."""
    # Immediate loop to self
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain("https://example.com/a", ["/a"])

    # 2-hop loop: A -> B -> A
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain("https://example.com/a", ["/b", "/a"])

    # 3-hop loop: A -> B -> C -> B
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain("https://example.com/a", ["/b", "/c", "/b"])

    # Canonical equivalence cycle (different case and port)
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain("https://example.com/a", ["https://EXAMPLE.COM:443/a#frag"])


def test_redirect_chain_max_hop_bounds() -> None:
    """Verify max redirect hop bounds are enforced strictly."""
    policy = WebSourceSafetyPolicy(max_redirect_hops=2)

    # 2 hops allowed
    dec = validate_redirect_chain("https://example.com/1", ["/2", "/3"], policy=policy)
    assert dec.redirect_hops == 2

    # 3 hops exceeds limit
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain("https://example.com/1", ["/2", "/3", "/4"], policy=policy)

    # 0 hops policy rejects any redirect
    policy_no_redirects = WebSourceSafetyPolicy(max_redirect_hops=0)
    assert validate_redirect_chain("https://example.com/1", (), policy=policy_no_redirects).redirect_hops == 0
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain("https://example.com/1", ["/2"], policy=policy_no_redirects)


def test_redirect_chain_origin_and_host_enforcement() -> None:
    """Verify same-origin, same-host, and allowed-hosts policy enforcement during redirects."""
    original = "https://example.com/start"

    # Default policy: require_same_origin=True, require_same_host=True
    # Cross-origin redirect rejected
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain(original, ["https://other.com/target"])

    # Subdomain redirect rejected under same-host policy
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain(original, ["https://sub.example.com/target"])

    # When require_same_origin=False and require_same_host=False: valid public cross-origin succeeds
    policy_open = WebSourceSafetyPolicy(require_same_origin=False, require_same_host=False)
    dec = validate_redirect_chain(original, ["https://other.com/target"], policy=policy_open)
    assert dec.original_url == "https://example.com/start"
    assert dec.target_url == "https://other.com/target"
    assert dec.origin == "https://other.com"
    assert dec.canonical_host == "other.com"

    # Even with cross-origin allowed, redirecting to private IP or invalid host is REJECTED
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain(original, ["https://10.0.0.1/admin"], policy=policy_open)
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain(original, ["http://other.com/insecure"], policy=policy_open)
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain(original, ["https://other.localhost/target"], policy=policy_open)

    # Allowed hosts policy
    policy_allowlist = WebSourceSafetyPolicy(
        require_same_origin=False,
        require_same_host=False,
        allowed_hosts=("example.com", "trusted-cdn.com"),
    )
    # Redirect to trusted CDN succeeds
    dec_cdn = validate_redirect_chain(original, ["https://trusted-cdn.com/asset"], policy=policy_allowlist)
    assert dec_cdn.target_url == "https://trusted-cdn.com/asset"

    # Redirect to non-allowlisted host fails
    with pytest.raises(WebSourceSafetyError):
        validate_redirect_chain(original, ["https://untrusted.com/asset"], policy=policy_allowlist)


def test_policy_object_instance_methods() -> None:
    """Verify WebSourceSafetyPolicy instance convenience methods validate_url and validate_redirect_chain."""
    policy = WebSourceSafetyPolicy(max_redirect_hops=3)

    dec_single = policy.validate_url("https://example.com/one")
    assert dec_single.target_url == "https://example.com/one"

    dec_chain = policy.validate_redirect_chain("https://example.com/one", ["/two", "/three"])
    assert dec_chain.target_url == "https://example.com/three"
    assert dec_chain.redirect_hops == 2


# =============================================================================
# 8. Policy Configuration Validation (Negative Tests)
# =============================================================================


@pytest.mark.parametrize(
    ("bad_hops", "category"),
    [
        (-1, "negative"),
        (21, "exceeds_max_20"),
        ("5", "string_type"),
        (5.0, "float_type"),
        (None, "none_type"),
    ],
)
def test_invalid_policy_max_hops_rejected(bad_hops: object, category: str) -> None:
    """Verify invalid max_redirect_hops values are rejected."""
    with pytest.raises(WebSourceSafetyError):
        WebSourceSafetyPolicy(max_redirect_hops=bad_hops)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_bool",
    [None, 1, 0, "True", [True]],
)
def test_invalid_policy_boolean_flags_rejected(bad_bool: object) -> None:
    """Verify non-bool values for policy flags are rejected."""
    with pytest.raises(WebSourceSafetyError):
        WebSourceSafetyPolicy(require_same_origin=bad_bool)  # type: ignore[arg-type]
    with pytest.raises(WebSourceSafetyError):
        WebSourceSafetyPolicy(require_same_host=bad_bool)  # type: ignore[arg-type]
    with pytest.raises(WebSourceSafetyError):
        WebSourceSafetyPolicy(allow_ip_literals=bad_bool)  # type: ignore[arg-type]


def test_invalid_allowed_hosts_rejected() -> None:
    """Verify invalid allowed_hosts sequences or types are rejected."""
    with pytest.raises(WebSourceSafetyError):
        WebSourceSafetyPolicy(allowed_hosts="example.com")  # type: ignore[arg-type]
    with pytest.raises(WebSourceSafetyError):
        WebSourceSafetyPolicy(allowed_hosts=(123,))  # type: ignore[arg-type]
    with pytest.raises(WebSourceSafetyError):
        WebSourceSafetyPolicy(allowed_hosts=("",))


# =============================================================================
# 9. No Network / DNS Calls Verification
# =============================================================================


def test_explicit_no_dns_or_socket_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify zero socket or DNS methods are touched during comprehensive evaluation."""
    calls: list[str] = []

    def trap(name: str):
        def handler(*args: object, **kwargs: object):
            calls.append(name)
            raise AssertionError(f"Unexpected call to {name}")
        return handler

    for fn_name in ["getaddrinfo", "gethostbyname", "gethostbyname_ex", "getnameinfo", "create_connection"]:
        monkeypatch.setattr(socket, fn_name, trap(fn_name))

    # Evaluate multiple candidate URLs and redirect chains
    test_urls = [
        "https://example.com/page",
        "https://93.184.216.34/",
        "https://[2606:2800:220:1:248:1893:25c8:1946]/",
        "https://xn--e1afmkfd.xn--p1ai/",
    ]
    for u in test_urls:
        dec = validate_web_url(u)
        assert dec.is_redirected is False

    dec_chain = validate_redirect_chain("https://example.com/a", ["/b", "/c"])
    assert dec_chain.redirect_hops == 2

    # Verify no socket/DNS functions were ever called
    assert calls == []

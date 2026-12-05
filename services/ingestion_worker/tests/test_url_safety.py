"""SSRF protection: the worker only opens public websites."""

import pytest

from ingestion.url_safety import UnsafeUrlError, check_url

PUBLIC_IP = "93.184.215.14"


def resolver(*addresses):
    """A fake DNS: every name resolves to these addresses."""
    return lambda host: list(addresses)


def no_dns(host):
    raise AssertionError("DNS must not be asked for this URL")


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/",
        "http://example.com/help?x=1",
        "https://example.com:443/",
        "http://Example.COM./",
    ],
)
def test_public_websites_are_allowed(url):
    check_url(url, resolver(PUBLIC_IP))


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://user:secret@example.com/",
        "https://example.com:8080/",
        "https://example.com:22/",
        "https:///no-host",
        "http://[::1",
    ],
)
def test_wrong_scheme_login_port_or_broken_urls_are_blocked(url):
    with pytest.raises(UnsafeUrlError):
        check_url(url, resolver(PUBLIC_IP))


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/",
        "http://postgres/",
        "http://core:8001/",
        "http://seaweedfs/",
        "http://printer.local/",
        "http://metadata.google.internal/",
        "http://app.localhost/",
    ],
)
def test_internal_host_names_are_blocked_without_asking_dns(url):
    with pytest.raises(UnsafeUrlError):
        check_url(url, no_dns)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.17.0.2",
        "192.168.1.1",
        "169.254.169.254",  # cloud metadata
        "100.64.0.1",  # carrier-grade NAT
        "0.0.0.0",
        "224.0.0.1",  # multicast
        "::1",
        "fd00::1",
        "fe80::1",
        "::ffff:10.0.0.1",  # IPv4 hidden in IPv6
    ],
)
def test_names_resolving_to_private_addresses_are_blocked(address):
    with pytest.raises(UnsafeUrlError):
        check_url("https://evil.example.com/", resolver(address))


def test_one_private_address_among_public_ones_is_enough_to_block():
    with pytest.raises(UnsafeUrlError):
        check_url("https://example.com/", resolver(PUBLIC_IP, "10.0.0.1"))


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1/", "http://169.254.169.254/latest/", "http://[::1]/", "http://2130706433/"],
)
def test_ip_addresses_in_the_url_are_checked(url):
    with pytest.raises(UnsafeUrlError):
        check_url(url, no_dns)


def test_public_ip_address_in_the_url_is_allowed():
    check_url(f"http://{PUBLIC_IP}/", no_dns)


def test_unknown_name_is_reported_plainly():
    def fails(host):
        raise OSError("Name or service not known")

    with pytest.raises(UnsafeUrlError, match="could not be found"):
        check_url("https://does-not-exist.example.com/", fails)

"""payments.client_ip — whose address a request is, behind the Cloudflare
tunnel on the home server."""
import ipaddress

from django.test import RequestFactory, SimpleTestCase, override_settings

from payments import client_ip

TUNNEL = "172.18.0.5"          # the cloudflared container on the compose network


def key(**meta):
    return client_ip.client_key(RequestFactory().get("/", **meta))


class ClientIpTests(SimpleTestCase):

    def test_through_the_tunnel_the_visitor_is_cf_connecting_ip(self):
        self.assertEqual(key(REMOTE_ADDR=TUNNEL, HTTP_CF_CONNECTING_IP="198.51.100.50"),
                         ("198.51.100.50", "198.51.100.50"))
        # every private and loopback peer counts as the tunnel by default
        for peer in ("10.1.2.3", "192.168.1.20", "127.0.0.1", "::1", "fd00::5"):
            self.assertEqual(key(REMOTE_ADDR=peer, HTTP_CF_CONNECTING_IP="198.51.100.51")[0],
                             "198.51.100.51", peer)

    def test_straight_to_gunicorn_the_visitor_is_the_peer(self):
        # A public peer wrote its own CF-Connecting-IP and X-Forwarded-For:
        # both are ignored.
        self.assertEqual(key(REMOTE_ADDR="198.51.100.9",
                             HTTP_CF_CONNECTING_IP="192.0.2.1",
                             HTTP_X_FORWARDED_FOR="192.0.2.2"),
                         ("198.51.100.9", "198.51.100.9"))

    def test_x_forwarded_for_is_never_read(self):
        self.assertEqual(key(REMOTE_ADDR=TUNNEL, HTTP_CF_CONNECTING_IP="198.51.100.1",
                             HTTP_X_FORWARDED_FOR="10.9.9.9, 198.51.100.1"),
                         ("198.51.100.1", "198.51.100.1"))
        self.assertEqual(key(REMOTE_ADDR=TUNNEL, HTTP_X_FORWARDED_FOR="198.51.100.1"),
                         ("unknown", ""))

    def test_the_tunnel_without_a_visitor_header_is_unknown_not_the_tunnel(self):
        self.assertEqual(key(REMOTE_ADDR=TUNNEL), ("unknown", ""))
        self.assertEqual(key(REMOTE_ADDR=TUNNEL, HTTP_CF_CONNECTING_IP="<script>"),
                         ("unknown", ""))

    def test_ipv6_is_counted_by_its_64(self):
        self.assertEqual(key(REMOTE_ADDR=TUNNEL, HTTP_CF_CONNECTING_IP="2001:DB8:1:2:3:4:5:6"),
                         ("2001:db8:1:2::/64", "2001:db8:1:2:3:4:5:6"))
        self.assertEqual(key(REMOTE_ADDR="2001:db8:abcd:12::99")[0], "2001:db8:abcd:12::/64")

    def test_garbage_goes_to_one_shared_bucket(self):
        garbage = [
            {"REMOTE_ADDR": ""},
            {"REMOTE_ADDR": "not-an-ip"},
            {"REMOTE_ADDR": "999.1.1.1"},
            {"REMOTE_ADDR": "1" * 5000},
            {"REMOTE_ADDR": TUNNEL, "HTTP_CF_CONNECTING_IP": "198.51.100.1, 198.51.100.2"},
            {"REMOTE_ADDR": TUNNEL, "HTTP_CF_CONNECTING_IP": ""},
        ]
        for meta in garbage:
            self.assertEqual(key(**meta), ("unknown", ""), meta)

    def test_addresses_are_normalised(self):
        self.assertEqual(key(REMOTE_ADDR=TUNNEL, HTTP_CF_CONNECTING_IP="::ffff:203.0.113.7"),
                         ("203.0.113.7", "203.0.113.7"))
        self.assertEqual(key(REMOTE_ADDR=TUNNEL, HTTP_CF_CONNECTING_IP=" 203.0.113.7 "),
                         ("203.0.113.7", "203.0.113.7"))
        self.assertEqual(key(REMOTE_ADDR="2001:db8::1%eth0"), ("2001:db8::/64", "2001:db8::1"))

    @override_settings(CLIENT_IP_TRUSTED_PROXIES=["172.18.0.0/16"])
    def test_the_trusted_networks_are_a_setting(self):
        self.assertEqual(key(REMOTE_ADDR=TUNNEL, HTTP_CF_CONNECTING_IP="198.51.100.5")[0],
                         "198.51.100.5")
        # 10.x is no longer trusted: its header is ignored, it is the visitor
        self.assertEqual(key(REMOTE_ADDR="10.0.0.2", HTTP_CF_CONNECTING_IP="198.51.100.5")[0],
                         "10.0.0.2")

    @override_settings(CLIENT_IP_HEADER="X-Real-IP")
    def test_the_header_is_a_setting(self):
        self.assertEqual(key(REMOTE_ADDR=TUNNEL, HTTP_X_REAL_IP="198.51.100.6",
                             HTTP_CF_CONNECTING_IP="192.0.2.9")[0], "198.51.100.6")

    def test_client_ip_returns_an_address_object(self):
        request = RequestFactory().get("/", REMOTE_ADDR=TUNNEL,
                                       HTTP_CF_CONNECTING_IP="198.51.100.7")
        self.assertEqual(client_ip.client_ip(request), ipaddress.ip_address("198.51.100.7"))
        self.assertIsNone(client_ip.client_ip(RequestFactory().get("/", REMOTE_ADDR="")))

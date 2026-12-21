"""Client addresses and the source networks the entrance reports for them.

The entrance's identity adapter must produce exactly these values in
X-Depositar-Client-Network, and the website must accept each one unchanged:
an IPv4 /24 or IPv6 /48 in Python's canonical text form. The website must
refuse every value in REFUSED.
"""

CLIENT_NETWORKS = (
    ("203.0.113.77", "203.0.113.0/24"),
    ("0.0.0.0", "0.0.0.0/24"),
    ("255.255.255.255", "255.255.255.0/24"),
    # An IPv4-mapped IPv6 address counts as its IPv4 network.
    ("::ffff:198.51.100.9", "198.51.100.0/24"),
    # One /48 is a whole site: its subnets share one network.
    ("2001:db8:abcd:12ff:1::5", "2001:db8:abcd::/48"),
    ("2001:DB8:abcd:ff::1", "2001:db8:abcd::/48"),
    ("2001:db8:0:ff::1", "2001:db8::/48"),
    ("2001:0:0:1234::1", "2001::/48"),
    # Zero groups before the prefix end are written out, not compressed.
    ("0:0:1:ff00::1", "0:0:1::/48"),
    ("0:1:0:ff00::1", "0:1::/48"),
    ("1:0:1::", "1:0:1::/48"),
    ("fe80::1", "fe80::/48"),
    ("ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff", "ffff:ffff:ffff::/48"),
    ("::1", "::/48"),
    ("::", "::/48"),
    # 6to4 (2002::/16) carries an IPv4 address and counts as its network.
    ("2002:cb00:7105::1", "203.0.113.0/24"),
    ("2002:c633:64ff:12::1", "198.51.100.0/24"),
    ("2002::1", "0.0.0.0/24"),
    ("2002:ffff:ffff:ffff::", "255.255.255.0/24"),
    ("2003:cb00:7105::1", "2003:cb00:7105::/48"),
    ("2001:2002::1", "2001:2002::/48"),
)
REFUSED = (
    "203.0.113.7/24",
    "203.0.113.0",
    "203.0.113.0/024",
    "2001:DB8:abcd::/48",
    "2001:db8:abcd:0:0:0:0:0/48",
    "2001:0db8:abcd::/48",
    "0::/48",
    " 203.0.113.0/24",
    "203.0.113.0/24\n",
    # Canonical, but not a prefix the entrance reports.
    "203.0.113.0/25",
    "203.0.0.0/16",
    "2001:db8:abcd:1200::/56",
    "2001:db8::/32",
    "2002:cb00:7100::/48",
)

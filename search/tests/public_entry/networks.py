"""Client addresses and the source networks the entrance reports for them.

The entrance's identity adapter must produce exactly these values in
X-Depositar-Client-Network, and the website must accept each one unchanged:
an IPv4 /24 or IPv6 /56 in Python's canonical text form. The website must
refuse every value in NON_CANONICAL.
"""

CLIENT_NETWORKS = (
    ("203.0.113.77", "203.0.113.0/24"),
    ("0.0.0.0", "0.0.0.0/24"),
    ("255.255.255.255", "255.255.255.0/24"),
    # An IPv4-mapped IPv6 address counts as its IPv4 network.
    ("::ffff:198.51.100.9", "198.51.100.0/24"),
    ("2001:db8:abcd:12ff:1::5", "2001:db8:abcd:1200::/56"),
    ("2001:DB8:abcd:ff::1", "2001:db8:abcd::/56"),
    ("2001:db8:0:ff::1", "2001:db8::/56"),
    # Zero groups before the prefix end are written out, not compressed.
    ("2001:0:0:1234::1", "2001:0:0:1200::/56"),
    ("0:0:0:ff00::1", "0:0:0:ff00::/56"),
    ("0:0:1:ff00::1", "0:0:1:ff00::/56"),
    ("fe80::1", "fe80::/56"),
    ("ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff", "ffff:ffff:ffff:ff00::/56"),
    ("::1", "::/56"),
    ("::", "::/56"),
)
NON_CANONICAL = (
    "203.0.113.7/24",
    "203.0.113.0",
    "203.0.113.0/024",
    "2001:DB8:abcd:1200::/56",
    "2001:db8:abcd:1200:0:0:0:0/56",
    "2001:0db8:abcd:1200::/56",
    "0::/56",
    " 203.0.113.0/24",
    "203.0.113.0/24\n",
)

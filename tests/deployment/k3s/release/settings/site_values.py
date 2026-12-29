"""The settings of a site that visitors reach through a front machine."""

VALUES = {
    "inputs": {
        "entryTLS": "entry-tls",
        "entrySettings": "entry-old",
        "entryMode": "mode",
    },
    "entryPolicy": {"quota_per_guest": 30, "quota_per_network": 60},
    "countryCollector": {"namespace": "monitoring", "release": "metrics"},
    "entry": {
        "origin": "https://office.example.test",
        "proxy": {
            "frontMachineCIDR": "192.0.2.7/32",
            "enabled": True,
            "clientFingerprints": ["a" * 64],
        },
    },
}

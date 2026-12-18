import json
import shutil
import ssl
import sys
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import (
    HTTPCookieProcessor,
    HTTPSHandler,
    Request,
    build_opener,
)

account, operation, argument = sys.argv[1:]
path = Path("/tmp/" + account + ".cookies")
if operation in ("snapshot", "restore"):
    backup = Path("/tmp/" + account + ".cookie-backup-" + argument)
    source, destination = (
        (path, backup) if operation == "snapshot" else (backup, path)
    )
    shutil.copyfile(source, destination)
    print(json.dumps({"changed": True}))
    raise SystemExit
jar = MozillaCookieJar(str(path))
jar.load(ignore_discard=True, ignore_expires=True)
if operation == "expire":
    cookie = next(cookie for cookie in jar if cookie.name == argument)
    cookie.expires = 1
    jar.save(ignore_discard=True, ignore_expires=True)
    print(json.dumps({"changed": True}))
    raise SystemExit
if operation == "tamper":
    cookie = next(cookie for cookie in jar if cookie.name == argument)
    offset = len(cookie.value) // 2
    replacement = "A" if cookie.value[offset] != "A" else "B"
    cookie.value = (
        cookie.value[:offset] + replacement + cookie.value[offset + 1 :]
    )
    jar.save(ignore_discard=True, ignore_expires=True)
    print(json.dumps({"changed": True}))
    raise SystemExit
origin = "https://public.test:9443"
opener = build_opener(
    HTTPCookieProcessor(jar),
    HTTPSHandler(
        context=ssl.create_default_context(cafile="/fixture/tls.crt")
    ),
)
if operation == "delete":
    saved = json.loads(Path("/tmp/" + account + ".session").read_text())
    request = Request(
        origin + "/api/session",
        method="DELETE",
        headers={
            "Origin": origin,
            "Authorization": "Bearer " + saved["token"],
        },
    )
else:
    raise ValueError("unsupported isolated cookie operation")
try:
    response = opener.open(request, timeout=10)
except HTTPError as error:
    response = error
response.read(128 * 1024)
jar.save(ignore_discard=True, ignore_expires=True)
print(json.dumps({"status": response.status}))

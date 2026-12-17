"""Opt-in real Anubis/Nginx acceptance with a disposable CPU-only fake gateway.

Only this fixture's Compose project is created/stopped. It publishes no host
ports, never imports inference code, and uses immutable preselected images.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from search.operations.deployment.public_entry.antibot import (
    ANUBIS_IMAGE,
    INGRESS,
    NETWORK,
    pinned_edge,
    render_antibot,
)
from search.operations.deployment.source_bundle import NGINX_BASE
from search.tests.public_entry.fixture import BROWSER_HEADERS
from tests.integration.public_entry import test_runtime as runtime_fixture
from tests.support.public_entry_images import PROBE_IMAGE

pytestmark = [pytest.mark.web, pytest.mark.oss_policy_anubis]

GATEWAY = r"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
calls=[]
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def handle_request(self):
        body=self.rfile.read(int(self.headers.get('Content-Length','0'))).decode()
        if self.path != '/stats':
            calls.append({'method':self.command,'path':self.path,'body':body,
                'client_ip':self.headers.get('X-Real-IP'),
                'forwarded_host':self.headers.get('X-Forwarded-Host'),
                'unlisted_headers':any(name.lower() in {
                    'forwarded','x-forwarded-for','x-forwarded-uri',
                    'x-anubis-status','x-depositar-subject','x-unused-fixture',
                } for name in self.headers),
                'has_bearer':self.headers.get('Authorization')
                    == 'Bearer fixture-session',
                'has_guest': '__Host-fixture-guest=guest'
                    in self.headers.get('Cookie','')})
        raw=json.dumps({'calls':calls}).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    do_GET=do_POST=do_DELETE=handle_request
HTTPServer(('0.0.0.0',9080),Handler).serve_forever()
"""

PROBE = (
    "\n"
    "import contextlib,hashlib,http.client,json,re,time,urllib.parse\n"
    "from http.cookies import SimpleCookie\n"
    "from html import unescape\n"
    "jar={}\n"
    "def request(method,path,body=None,headers=None,cookies=None,"
    "timeout=10):\n"
    "    h={'Host':'public.test:9443','Origin':'https://public.test:"
    "9443',\n"
    "       'Accept-Encoding':'gzip'}\n"
    f"    h.update({BROWSER_HEADERS!r})\n"
    "    h.update(headers or {})\n"
    "    selected=jar if cookies is None else cookies\n"
    "    if selected: h['Cookie']='; '.join(k+'='+v for k,v in selected."
    "items())\n"
    "    c=http.client.HTTPConnection('public-edge',8080,timeout=timeout)\n"
    "    c.request(method,path,body=body,headers=h)\n"
    "    r=c.getresponse(); raw=r.read(); fields=r.getheaders()\n"
    "    if r.getheader('Content-Encoding')=='gzip':\n"
    "        import gzip\n"
    "        raw=gzip.decompress(raw)\n"
    "    for name,value in fields:\n"
    "        if name.lower()=='set-cookie':\n"
    "            parsed=SimpleCookie();parsed.load(value)\n"
    "            if cookies is None:\n"
    "                for key,m in parsed.items():\n"
    "                    if m['max-age']=='-1': jar.pop(key,None)\n"
    "                    else: jar[key]=m.value\n"
    "    result=(r.status,dict((k.lower(),v) for k,v in fields),raw."
    "decode(errors='replace'))\n"
    "    c.close(); return result\n"
    "def stats(): return json.loads(request('GET','/stats')[2])['calls']\n"
    "assert request('GET','/')[0]==200\n"
    "baseline=len(stats())\n"
    "for path in ['/api/session','/api/turn']:\n"
    "    code,headers,body=request('POST',path,'{}',{'X-Anubis-Status':"
    "'PASS','X-Real-IP':'8.8.8.8'})\n"
    "    assert code==403,(path,code,body)\n"
    "    assert headers['content-type'].startswith('application/json'),"
    "headers\n"
    "    assert json.loads(body)['error']=={'code':'challenge_required',"
    "'verification_path':'/verify'},body\n"
    "assert len(stats())==baseline\n"
    "assert request('DELETE','/api/session')[0]==200\n"
    "verify_path='/verify?lang=en'\n"
    "code,headers,body=request('GET',verify_path,"
    "headers={'Accept-Language':'zh-TW,zh;q=0.9,en;q=0.8',"
    "'X-Unused-Fixture':'fixture','Authorization':'Bearer fixture-session',"
    "'X-Real-IP':'192.0.2.1','X-Request-ID':'5'*32})\n"
    "assert headers.get('x-fixture-anubis-headers')=='checked'\n"
    "assert headers['x-fixture-anubis-request-id']==headers['x-request-id']\n"
    "assert headers['x-request-id']!='5'*32\n"
    "assert code==403 and '<html' in body.lower(),(code,body[:200])\n"
    'assets=re.findall(r\'(?:href|src)="(/\\.within\\.website/[^"]+)"\',body)\n'
    "assert any('/main.mjs' in asset for asset in assets),assets\n"
    "assert any('/xess/' in asset for asset in assets),assets\n"
    "for asset in assets:\n"
    "    assert request('GET',unescape(asset))[0]==200,asset\n"
    'match=re.search(r\'<script[^>]*id="anubis_challenge"[^>]*>(.'
    "*?)</script>',body,re.S)\n"
    "assert match,body[:1000]\n"
    "challenge=json.loads(unescape(match.group(1)))\n"
    "data=challenge['challenge']; difficulty=challenge['rules']['difficu"
    "lty']\n"
    "nonce=0\n"
    "while True:\n"
    "    response=hashlib.sha256((data['randomData']+str(nonce))."
    "encode()).hexdigest()\n"
    "    if response.startswith('0'*difficulty): break\n"
    "    nonce+=1\n"
    "assert nonce<1000000,nonce\n"
    "query=urllib.parse.urlencode({'id':data['id'],'response':response,"
    "'nonce':nonce,\n"
    "    'redir':'https://public.test:9443'+verify_path,'elapsedTime':1000})\n"
    "code,headers,body=request('GET','/.within."
    "website/x/cmd/anubis/api/pass-challenge?'+query)\n"
    "assert code==302,(code,body)\n"
    "assert headers['location']=='https://public.test:9443'+verify_path,"
    "headers\n"
    "assert 'Secure' in headers['set-cookie'] and 'HttpOnly' in "
    "headers['set-cookie'],headers\n"
    "for path,target in [(verify_path,'/?lang=en'),"
    "('/verify?lang=zh-TW','/?lang=zh-TW'),('/verify','/'),"
    "('/verify?lang=fr','/')]:\n"
    "    code,headers,body=request('GET',path)\n"
    "    assert (code,headers.get('location'))==(302,target),"
    "(path,code,headers.get('location'))\n"
    "code,headers,body=request('GET','/verify?redir=https://untrusted."
    "invalid/')\n"
    "assert code==302 and headers['location']=='/',(code,headers,body)\n"
    "time.sleep(1)\n"
    "assert request('POST','/api/session','{\"query\":"
    '"fixture"}\')[0]==200\n'
    "assert stats()[-1]['method']=='POST' and "
    "stats()[-1]['body']=='{\"query\":\"fixture\"}'\n"
    "assert stats()[-1]['client_ip']!='8.8.8.8'\n"
    "assert request('POST','/api/turn','{}')[0]==200\n"
    "valid=dict(jar)\n"
    "bad={k:('invalid' if 'auth' in k else v) for k,v in valid.items()}\n"
    "assert request('POST','/api/turn','{}',cookies=bad)[0]==403\n"
    "assert request('GET','/.within.website/x/cmd/anubis/api/check')[0]="
    "=404\n"
    "assert request('GET','/_antibot_check')[0]==404\n"
    "for path in ('/x/cmd/anubis/api/imprint','/x/cmd/anubis/static/unknown',"
    "'/x/xess/unknown'):\n"
    "    assert request('GET','/.within.website'+path)[0]==404,path\n"
    "assert request('GET','/',headers={'X-Fixture-Size':'x'*8192})[0]==400\n"
    "large={'X-Fixture-'+str(i):'x'*7000 for i in range(3)}\n"
    "assert request('GET','/',headers=large)[0]==400\n"
    "many={'X-Fixture-'+str(i):'value' for i in range(65)}\n"
    "assert request('GET','/',headers=many)[0]==400\n"
    "connection=http.client.HTTPConnection('public-edge',8080,timeout=10)\n"
    "with contextlib.closing(connection) as c:\n"
    "    c.putrequest('GET','/',skip_host=True)\n"
    "    c.putheader('Host','public.test:9443')\n"
    "    c.putheader('Content-Type','application/json')\n"
    "    c.putheader('content-type','application/json')\n"
    "    c.endheaders()\n"
    "    assert c.getresponse().status==400\n"
    "headers={'Authorization':'Bearer fixture-session',"
    "'Forwarded':'for=192.0.2.1','X-Forwarded-For':'192.0.2.1',"
    "'X-Forwarded-Uri':'/unused','X-Forwarded-Host':'unused.test',"
    "'X-Anubis-Status':'fixture','X-Depositar-Subject':'fixture',"
    "'X-Unused-Fixture':'fixture'}\n"
    "cookies={**valid,'__Host-fixture-guest':'guest'}\n"
    "assert request('POST','/api/turn','{}',headers,cookies)[0]==200\n"
    "observed=stats()[-1]\n"
    "assert observed['has_bearer'] and observed['has_guest'],observed\n"
    "assert observed['forwarded_host']=='public.test:9443',observed\n"
    "assert not observed['unlisted_headers'],observed\n"
    "print(json.dumps({'status':'passed','cookie':valid,"
    "'upstream_calls':len(stats()),\n"
    "    'challenge_required_json':True,'post_preserved':True,"
    "    'fixed_redirect':True,'spoofed_pass_rejected':True}))\n"
)


@unittest.skipUnless(
    os.environ.get("DEPOSITAR_TEST_ANTIBOT_RUNTIME") == "1",
    "real Anubis acceptance requires explicit isolated CPU test opt-in",
)
class AntibotRuntimeTests(unittest.TestCase):
    def command(self, *argv, timeout=45):
        result = subprocess.run(
            argv, text=True, capture_output=True, timeout=timeout, check=False
        )
        if result.returncode:
            self.fail(
                "isolated antibot command failed: " + result.stderr[-2000:]
            )
        return result.stdout

    def compose(self, *args, timeout=45):
        return self.command(
            "docker",
            "compose",
            "--project-name",
            self.project,
            "--file",
            str(self.compose_file),
            *args,
            timeout=timeout,
        )

    def prepare_browser_tls(self, directory, edge):
        directory.mkdir(mode=0o700)
        self.command(
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=public.test",
            "-addext",
            "subjectAltName=DNS:public.test",
            "-keyout",
            str(directory / "key.pem"),
            "-out",
            str(directory / "cert.pem"),
        )
        edge["volumes"].append(
            {
                "type": "bind",
                "source": str(directory),
                "target": "/fixture-tls",
                "read_only": True,
            }
        )

    def check_browser_assets(self):
        image = os.environ.get("DEPOSITAR_TEST_ANUBIS_BROWSER_IMAGE")
        if not image:
            return
        web = runtime_fixture.ROOT / "web"
        script = Path(__file__).with_name("anubis_assets.cjs").read_text()
        container = self.project + "-browser"
        try:
            self.command(
                "docker",
                "run",
                "--rm",
                "--name",
                container,
                "--pull",
                os.getenv(
                    "DEPOSITAR_TEST_ANUBIS_BROWSER_PULL_POLICY", "missing"
                ),
                "--network",
                f"{self.project}_{NETWORK}",
                "--user",
                f"{os.geteuid()}:{os.getegid()}",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "-e",
                "NVIDIA_VISIBLE_DEVICES=void",
                "-e",
                "HOME=/tmp/browser-home",
                "--shm-size",
                "256m",
                "--mount",
                f"type=bind,src={web},dst=/web,readonly",
                "--workdir",
                "/web",
                image,
                "node",
                "-e",
                script,
                timeout=180,
            )
        except subprocess.TimeoutExpired:
            subprocess.run(
                ["docker", "rm", "-f", container],
                capture_output=True,
                timeout=15,
                check=False,
            )
            raise AssertionError(
                "isolated Chromium fixture timed out"
            ) from None

    def test_real_challenge_gate_keeps_json_and_post_boundaries_across_restart(
        self,
    ):
        uid, gid = os.geteuid(), os.getegid()
        if uid == 0:
            self.skipTest("disposable runtime requires a non-root operator")
        with tempfile.TemporaryDirectory(
            prefix="depositar-antibot-runtime-"
        ) as tmp:
            root = Path(tmp)
            root.chmod(0o700)
            private = root / "public-entry"
            private.mkdir(mode=0o700)
            signing_key = root / "signing-key"
            signing_key.write_text("a" * 64 + "\n")
            signing_key.chmod(0o600)
            network = runtime_fixture.PublicEntryRuntimeFixture.networks()[
                "website"
            ]
            config = SimpleNamespace(
                network_subnets={
                    NETWORK: network["ipam"]["config"][0]["subnet"]
                },
                antibot_enabled=True,
                antibot_signing_key_file=signing_key,
                state_root=root,
                public_origin="https://public.test:9443",
                trusted_proxy_cidrs=(),
                loopback_port=18084,
            )
            plan = render_antibot(config)
            for name, content in plan["assets"].items():
                path = private / name
                if name == "antibot-nginx.conf":
                    content = content.replace(
                        "http://antibot:8923", "http://anubis-observer:8924"
                    ).replace(
                        "listen 8080;",
                        "listen 8080; listen 9443 ssl; "
                        "ssl_certificate /fixture-tls/cert.pem; "
                        "ssl_certificate_key /fixture-tls/key.pem;",
                    )
                path.write_text(content)
                path.chmod(0o600)
            (private / "antibot-data").mkdir(mode=0o700)
            for name, content in (
                ("gateway.py", GATEWAY),
                ("probe.py", PROBE),
                (
                    "observer.py",
                    Path(__file__).with_name("anubis_observer.py").read_text(),
                ),
            ):
                path = root / name
                path.write_text(content)
                path.chmod(0o600)
            images = {
                "anubis": ANUBIS_IMAGE,
                "nginx": NGINX_BASE,
                "python": PROBE_IMAGE,
            }
            for name, image in images.items():
                images[name] = self.command(
                    "docker", "image", "inspect", image, "--format", "{{.Id}}"
                ).strip()
                self.assertRegex(images[name], r"^sha256:[0-9a-f]{64}$")
            services = plan["services"]
            services["public-edge"].pop("ports")
            services["public-edge"]["networks"].pop(INGRESS)
            services["public-edge"]["networks"][NETWORK]["aliases"] = [
                "public.test"
            ]
            services["public-edge"]["image"] = images["nginx"]
            self.prepare_browser_tls(
                root / "browser-tls", services["public-edge"]
            )
            services["antibot"]["image"] = images["anubis"]
            common = {
                "image": images["python"],
                "user": f"{uid}:{gid}",
                "runtime": "runc",
                "read_only": True,
                "cpus": 0.25,
                "mem_limit": "64m",
                "pids_limit": 32,
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "networks": [NETWORK],
                "environment": {
                    "NVIDIA_VISIBLE_DEVICES": "void",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
                "volumes": [
                    {
                        "type": "bind",
                        "source": str(root),
                        "target": "/fixture",
                        "read_only": True,
                    }
                ],
            }
            services["public-entry"] = {
                **common,
                "entrypoint": ["python", "/fixture/gateway.py"],
                "depends_on": {
                    "public-edge": {"condition": "service_healthy"}
                },
            }
            services["anubis-observer"] = {
                **common,
                "entrypoint": ["python", "/fixture/observer.py"],
            }
            services["probe"] = {
                **common,
                "entrypoint": ["python", "-c", "import time; time.sleep(600)"],
            }
            services["second-probe"] = dict(services["probe"])
            network["ipam"]["config"][0]["ip_range"] = pinned_edge(
                config.network_subnets[NETWORK]
            )[0]
            self.project = "depositar-antibot-test-" + uuid.uuid4().hex[:12]
            self.compose_file = root / "compose.json"
            self.compose_file.write_text(
                json.dumps(
                    {
                        "services": services,
                        "networks": {NETWORK: network},
                    }
                )
            )
            self.compose_file.chmod(0o600)
            try:
                self.compose("up", "--detach", "--wait", timeout=90)
                self.check_browser_assets()
                outcome = json.loads(
                    self.compose(
                        "exec",
                        "-T",
                        "probe",
                        "python",
                        "/fixture/probe.py",
                        timeout=150,
                    )
                )
                self.assertEqual(outcome.pop("status"), "passed")
                cookie = outcome.pop("cookie")
                cookie_header = "; ".join(
                    k + "=" + v for k, v in cookie.items()
                )
                request_script = (
                    "import http.client,json; c=http.client."
                    "HTTPConnection('public-edge',8080,timeout=10); "
                    "c.request('POST','/api/turn',body='{}',headers="
                    + repr(
                        {
                            "Host": "public.test:9443",
                            "Cookie": cookie_header,
                            **BROWSER_HEADERS,
                        }
                    )
                    + "); r=c.getresponse(); print(json."
                    "dumps({'status':r.status,'body':r.read()."
                    "decode()}))"
                )
                # Another socket address cannot reuse the first browser's
                # proof.
                second = json.loads(
                    self.compose(
                        "exec",
                        "-T",
                        "second-probe",
                        "python",
                        "-c",
                        request_script,
                    )
                )
                self.assertEqual(second["status"], 403)
                self.assertEqual(
                    json.loads(second["body"])["error"]["code"],
                    "challenge_required",
                )
                time.sleep(1)
                self.compose("stop", "antibot")
                unavailable = json.loads(
                    self.compose(
                        "exec", "-T", "probe", "python", "-c", request_script
                    )
                )
                self.assertEqual(unavailable["status"], 503)
                self.compose("up", "--detach", "--wait", "antibot", timeout=60)
                recovered = json.loads(
                    self.compose(
                        "exec", "-T", "probe", "python", "-c", request_script
                    )
                )
                self.assertEqual(recovered["status"], 200)
                self.assertFalse(
                    (private / "antibot-data" / "anubis.bdb").exists()
                )
            except AssertionError as error:
                logs = self.compose(
                    "logs",
                    "--no-color",
                    "--tail",
                    "30",
                    "public-edge",
                    "antibot",
                )
                self.fail(str(error) + "\n" + logs[-4000:])
            finally:
                self.compose("down", "--volumes", timeout=60)


if __name__ == "__main__":
    unittest.main()

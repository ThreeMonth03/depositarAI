"""Compare what the language models read on our site and on one abroad."""

import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from depositarai.api.conversation.overview import evidence
from depositarai.site import SITE
from tests.support.site_requests import requests

CANADA = {
    "address": "https://open.example.org",
    "name": {"zh": "開放資料", "en": "Open Data"},
    "filter": "",
    "types": [],
    "fields": {},
    "country": "Canada",
}
# We measured the models with these requests. If you change one on purpose,
# measure again before you write its new digest here.
OURS = {
    "second opinion": (
        "be511d78ce1e7b743337c7084e8f7be16da1cef9658502bcc70f3ecabcd0f0e4"
    ),
    "section about the site": (
        "2abfda6faa12907288196b2b3832d942581eddd3d9428fbe06f8889cce66f93f"
    ),
    "plan": "d6f2a07158ff92f7f4b0f9cc9dc00916722c459db7d56d04dc3f573720ed6f33",
    "plan with every note": (
        "3d37c55d651530891adada3d2127fdb2eb6e2a7bda1fcd2b7cb8a80d650de3d8"
    ),
    "plan again, unusable": (
        "f1a7881f9f0efc4433814ef09c9918f11403ab8e65776d4b7b5ee1f36b44775e"
    ),
    "plan again, unchanged": (
        "96045ead61a6eb77f75abe0d7a5caccaf9fd7fd169ac720a32c551b95d594e81"
    ),
    "plan again, unchanged with limits": (
        "191d67b12543080562bb44e8cb2237b378678b759ecf20c70ad06c60e9accbc6"
    ),
    "plan again, no_topic": (
        "3734e32f6dea5d01fdfd5e0e663b2a796adaff68b9e23e03e8cc1cf8d00c3fe7"
    ),
    "plan again, possible_search": (
        "4a5d4ecda61445990bb15e6b3621c1c0d5ff8ad58899ce1311304cec2d865a2f"
    ),
    "plan again, refused": (
        "397f5a0615a541bba8968a299edd3abc9306c317b1cacdd41b8f7e3ed0b8c0bd"
    ),
    "which list": (
        "52029f4e124918eb2316d7ccf06c1ca923b50c4a2b5aba076e6af6cc78ceed20"
    ),
    "into Chinese": (
        "c144dfc8cd0b295c5365b5557b3c5088cd150022b5bd95e4e540e514fb13320b"
    ),
    "lake into Chinese": (
        "a6bcdad4df7c6c351e7f0670916b1970cab3661e4b1b17a067db47dc42e520e7"
    ),
    "into English": (
        "cb8108846b3264f31356f3d975acbb9196ce699c3e91825877e6421a93a6cf10"
    ),
    "lake into English": (
        "9a83be4a4346e8e42b552f1a96b70ef5dc28ba01be602c67a875129443d1e6d1"
    ),
    "catalog answer": (
        "f03afed6c0ccf44cf9b14dea72f7d32ea7b39191ac8afa27fd09c515548c2b41"
    ),
    "file quotes": (
        "955425c274ed49cfeade3117870748ae73473b63eb1cca0fa0e2fe99fb8868e1"
    ),
    "choose an agent": (
        "4b511ac3aa543b69f1cdcd8c1f2e6fc4752f9dd3a16544d57d2e59ef865cea78"
    ),
    "agent": (
        "6e728ed702765751b5b3a2a830afaf1ecdd95ed953783a88411111bd117eb04c"
    ),
    "summary in Chinese": (
        "a01b2270bddcf395b31d04023b57e286226a70e5fb89e7b9a0c31efe748aedcf"
    ),
    "summary in English": (
        "21494816f05cce47fc6496b82b3c6a8aab03c3a168a0db42f8fa880e3bbf2ac5"
    ),
    "find facts": (
        "6bb581396acd089e62bf6c0b8a9935db10c53dc65283a4dc83072ad2938a0ccf"
    ),
    "check facts": (
        "bd3f021ac16348ef044c4faae3863534ef1f2c821943f36a97e7419d9957e7d6"
    ),
    "upload groups": (
        "07ca7c6f3ff84a7e7ea4ac6a2082a9266be8e6073e8be9a254acd4918472cbe4"
    ),
}
# Names that the program doesn't find by itself.
MORE_NAMES = (
    *("Taiwan", "臺灣", "Sun Moon Lake"),
    *("Lugu", "鹿谷", "能高", "八煙"),
)
# The page is in English and in the Chinese of Taiwan on every site.
OUR_CHINESE = ("臺灣的繁體中文", "Traditional Chinese as used in Taiwan).")


def run(*command, site=CANADA):
    """Run Python with the settings of another site."""
    process = subprocess.run(
        [sys.executable, *command],
        cwd=Path(__file__).parents[3],
        env={**os.environ, "DEPOSITAR_SITE": json.dumps(site)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert process.returncode == 0, process.stderr
    return process.stdout


@pytest.fixture(scope="module")
def theirs():
    return json.loads(run("-m", "tests.support.site_requests"))


def taiwanese(text):
    """Return the names of places in Taiwan that a request has."""
    text = text.replace("\\n", "\n")
    for words in OUR_CHINESE:
        text = text.replace(words, "")
    found = {text[p.start : p.end] for p in evidence._places(text)}
    return found | {name for name in MORE_NAMES if name in text}


def digests(sent):
    return {
        name: sha256(text.encode()).hexdigest() for name, text in sent.items()
    }


def test_our_site_sends_the_measured_requests():
    sent = requests()
    assert digests(sent) == OURS
    # The next test looks for such names abroad.
    assert taiwanese(sent["plan"]) == {"Yilan", "臺南", "能高", "八煙"}


@pytest.mark.parametrize("country", [{}, {"country": "taiwan"}])
def test_another_catalog_about_taiwan_keeps_the_requests(country):
    site = {key: CANADA[key] for key in CANADA.keys() - {"country"}}
    # The summary has the name of the catalog.
    site |= {"name": SITE.name, **country}
    sent = json.loads(run("-m", "tests.support.site_requests", site=site))
    assert digests(sent) == OURS


def test_a_site_abroad_names_its_country_and_no_place_in_taiwan(theirs):
    assert theirs.keys() == OURS.keys()
    # The two questions about the lake name it themselves.
    named = {name: taiwanese(text) for name, text in theirs.items()}
    assert {name: places for name, places in named.items() if places} == {
        "lake into Chinese": {"Sun Moon Lake"},
        "lake into English": {"日月潭"},
    }
    assert {name for name, text in theirs.items() if "Canada" in text} == {
        "into Chinese",
        "lake into Chinese",
        "into English",
        "lake into English",
    }


def test_the_examples_of_a_site_abroad_work_there():
    run(
        "-c",
        "from tests.api.conversation.turn.ask import test_prompts as t\n"
        "t.test_the_tests_find_every_example()\n"
        "for one in t.prompt_examples():\n"
        "    t.test_prompt_examples_match_what_the_code_sends_and_accepts("
        "one)\n"
        "    t.test_each_condition_of_an_example_limits_the_search(one)",
    )

"""The Sources tab's list: its order, sources turned off, links imported and
exported, news, and what's changed while they're read. The sources themselves
are stood in for.

    python3 -I tests/test_sources.py"""

import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import rmtree  # noqa: E402
from siboot import app as app_mod, http, sources, state, web  # noqa: E402

OWN, ONE, TWO = sources.BUILT_IN, "https://one.example/apps.json", "https://two.example/apps.json"


def source(name, *apps, news=()):
    return {"name": name, "news": list(news), "apps": [{
        "name": a, "bundleIdentifier": a, "versions": [{"version": "1.0", "downloadURL": "https://x/%s.ipa" % a}]} for a in apps]}


def story(title, date, **more):
    return dict({"title": title, "caption": "About " + title, "date": date, "identifier": title}, **more)


class Case(unittest.TestCase):
    """`self.docs`: what each source says (a text: why it can't be reached);
    `self.asked`: their links, as they're read."""

    def setUp(self):
        rmtree(state.home())
        self.docs, self.asked = {OWN: source("Own", "own.app")}, []

        def get(c, url, accept):
            self.asked.append(url)
            doc = self.docs.get(url, "no such host")
            if isinstance(doc, str):
                raise http.HttpError(doc)
            return mock.Mock(ok=True, json=lambda: doc)

        p = mock.patch.object(sources, "get", get)
        p.start()
        self.addCleanup(p.stop)
        self.siboot = app_mod.App()

    def act(self, action, **args):
        return web.action(self.siboot, dict(args, action=action), None)

    def settled(self):
        """The state once the sources are read and no task runs."""
        end = time.monotonic() + 8
        while time.monotonic() < end:
            s = self.siboot.snapshot()
            if not s["refreshing"] and not (s["task"] and s["task"]["running"]):
                return s
            time.sleep(.01)
        self.fail("it went on")

    def listed(self):
        return [s["url"] for s in sources.sources()]


class List(Case):
    def test_links_in_a_text(self):
        for text, links in ((ONE + "\n" + TWO + "\n", [ONE, TWO]), ("See %s, and (%s)." % (ONE, TWO), [ONE, TWO]),
                            ("altstore://source?url=%s feather://source?url=%s" % (ONE, TWO), [ONE, TWO]),
                            ('["%s", "%s", "%s"]' % (ONE, TWO, ONE), [ONE, TWO]),
                            ('{"sources": [{"name": "One", "url": "%s"}, {"sourceURL": "%s"}, 3]}' % (ONE, TWO), [ONE, TWO]),
                            ("nothing here", []), ("", []), ("[1, null]", []), ("ftp://x.y/z", [])):
            self.assertEqual(sources.links_in(text), links, text)

    def test_the_order_and_what_is_off_are_kept(self):
        self.docs.update({ONE: source("One", "a"), TWO: source("Two", "b")})
        for url in (ONE, TWO):
            self.assertTrue(self.act("add_source", url=url)["ok"])
        self.assertEqual([s["name"] for s in self.settled()["sources"]], ["Own", "One", "Two"])
        self.asked.clear()
        self.act("move_source", url=TWO, up=True)
        self.act("move_source", url=OWN)
        self.act("move_source", url=TWO, up=True)       # first already
        self.assertEqual((self.listed(), self.asked), ([TWO, OWN, ONE], []), "nothing to read again")
        self.act("set_source", url=TWO, off=True)
        self.act("set_source", url=OWN, off=True)
        s = self.settled()
        self.assertEqual([(x["url"], x["off"]) for x in s["sources"]], [(TWO, True), (OWN, False), (ONE, False)],
                         "FrizzleM's stays on")
        self.assertEqual([a["name"] for a in s["catalog"]], ["a", "own.app"])
        self.assertNotIn(TWO, self.asked)
        self.act("set_source", url=TWO, off=False)
        self.assertEqual([a["name"] for a in self.settled()["catalog"]], ["a", "b", "own.app"])
        self.act("remove_source", url=ONE)
        self.act("remove_source", url=OWN)
        self.settled()
        self.assertEqual(self.listed(), [TWO, OWN])

    def test_what_changes_while_they_are_read_stays(self):
        """The round's end used to put back the list it had started with."""
        self.docs.update({ONE: source("One", "a"), TWO: source("Two", "b")})
        self.act("add_source", url=ONE)
        self.settled()
        reading, on = threading.Event(), threading.Event()
        get = sources.get

        def slow(c, url, accept):
            reading.set()
            on.wait(5)
            return get(c, url, accept)
        with mock.patch.object(sources, "get", slow):
            self.act("sources_refresh")
            self.assertTrue(reading.wait(5))
            self.act("add_source", url=TWO)
            self.act("remove_source", url=ONE)
            on.set()
            s = self.settled()
        self.assertEqual([(x["url"], x["name"]) for x in s["sources"]], [(OWN, "Own"), (TWO, "Two")])
        self.assertEqual([a["name"] for a in s["catalog"]], ["b", "own.app"])
        self.assertEqual(self.listed(), [OWN, TWO])


class Import(Case):
    def test_each_is_read_and_only_sources_are_added(self):
        self.docs.update({ONE: source("One", "a"), TWO: {"hello": 1}, "https://gone.example": "connection refused"})
        text = "\n".join([OWN, ONE, TWO, "https://gone.example"])
        self.act("import_sources", text=text)
        s = self.settled()
        self.assertEqual(s["task"]["result"], "Added 1 source. You already had 1 of them. Not added: two.example (not a source), "
                                              "gone.example (could not reach the source (connection refused)).")
        self.assertEqual([x["name"] for x in s["sources"]], ["Own", "One"])
        self.assertEqual([a["name"] for a in s["catalog"]], ["a", "own.app"])
        self.assertEqual(self.asked.count(ONE), 1, "read once")
        self.act("import_sources", text=ONE)
        self.assertEqual(self.settled()["task"]["result"], "You already had 1 of them.")
        for text, said in (("nothing", "There's no source link in it."), (TWO, "Not added: two.example (not a source).")):
            self.act("import_sources", text=text)
            self.assertEqual(self.settled()["task"]["error"], said)


class News(Case):
    def test_the_newest_first_and_only_of_those_shown(self):
        self.docs.update({
            ONE: source("One", "a", news=[story("Old", "2026-01-02"), story("New", "2026-12-20T10:00:00Z", appID="a",
                        url="https://one.example/new", imageURL="https://one.example/new.png"), {"caption": "no title"}]),
            TWO: source("Two", "b", news=[story("Middle", "2026-06-01", url="javascript:alert(1)", imageURL="http://x/y.png")])})
        self.act("add_source", url=ONE)
        self.act("add_source", url=TWO)
        news = self.settled()["news"]
        self.assertEqual([n["title"] for n in news], ["New", "Middle", "Old"])
        self.assertEqual((news[0]["app"], news[0]["url"], news[0]["image"], news[0]["source"]),
                         ("a", "https://one.example/new", "https://one.example/new.png", "One"))
        self.assertEqual((news[1]["url"], news[1]["image"]), ("", ""), "only https:// links")
        self.act("set_source", url=ONE, quiet=True)
        self.assertEqual([n["title"] for n in self.siboot.snapshot()["news"]], ["Middle"])
        self.act("set_source", url=ONE, quiet=False)
        self.act("set_source", url=TWO, off=True)
        self.assertEqual([n["title"] for n in self.settled()["news"]], ["New", "Old"])
        # A source that can't be reached keeps its news, the next time siboot starts too.
        self.docs[ONE] = "connection refused"
        self.act("sources_refresh")
        self.assertEqual([n["title"] for n in self.settled()["news"]], ["New", "Old"])
        self.assertEqual([n["title"] for n in app_mod.App().snapshot()["news"]], ["New", "Old"])

    def test_a_source_with_odd_news(self):
        for odd in (None, {}, "x", [None, 3, {"title": 5, "date": 7}, {"title": "  "}]):
            told = sources.parse_news({"news": odd}, {"name": "N", "url": ONE})
            self.assertEqual([n["title"] for n in told], ["5"] if isinstance(odd, list) else [], odd)
        many = {"news": [story("n%d" % i, "2026-01-%02d" % (i + 1)) for i in range(20)]}
        self.assertEqual(len(sources.parse_news(many, {"name": "N", "url": ONE})), sources.NEWS)


if __name__ == "__main__":
    unittest.main()

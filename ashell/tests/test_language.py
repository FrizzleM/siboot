"""The page's languages: each table whole, with every text the page has and
every one siboot sends it, and none that's gone from both; the language a
browser asks for; and the page's lookup itself, where there's a Node to run it.

    python3 -I tests/test_language.py"""

import ast
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import rmtree  # noqa: E402
from siboot import language, state, web  # noqa: E402

SIBOOT = os.path.dirname(os.path.abspath(language.__file__))
OTHERS = [code for code in language.NAMES if code != "en"]
MARK = re.compile(r"%(?:(\d)\$)?([@#])")

# What the page has that no language changes: names, of Apple's capabilities too, and what a-Shell's own actions say.
NAMES = set("""a-Shell AltStore Apple BariStore Cyberfilo iOS iPhone iPod LiveContainer Loopback Madeira Portal SideInstaller SideStore
    siboot Store TV touch Watch App Accessory Addressing Audio Center Configuration Data Debugging Extended Game Groups
    In-App Increased Inter-App Limit Memory Personal Protection Purchase Virtual VPN Wireless Command Execute
    Long""".split())
AS_THEY_ARE = set(language.NAMES.values()) | {"siboot refresh", "siboot refresh tv",
                                              "Open the app to execute the commands?"}
# What says a text the page shows, in siboot's Python: these calls and errors, and what a task's function returns.
SAYS = {"status", "note", "confirm", "ask", "choose", "guide", "hold", "CodePrompt", "Failure", "Refused",
        "CertificateError", "LocationError", "CustomizeError", "LinkError", "TVError"}
RETURNS = {"app.py", "appletv.py", "devportal.py", "location.py", "sidebyside.py"}
ENGLISH = {"Not a file siboot exports."}     # for whoever asks by hand: the page asks for none that isn't one


@functools.lru_cache(None)
def table(code):
    return language.table(code)


KEYS = list(table("it"))
ALL_KEYS = "\n".join(KEYS)


def page():
    with open(os.path.join(SIBOOT, "web.html"), encoding="utf-8") as f:
        return f.read()


def straight(text):
    return text.replace("’", "'")


@functools.lru_cache(None)
def page_texts():
    """[(line, text)]: the script's strings, those added to each other as one."""
    html = page()
    at = html.index("<script>") + len("<script>")
    js, line, tokens, i = html[at:html.index("</script>")], html[:at].count("\n") + 1, [], 0
    escape = {"n": "\n", "t": "\t"}

    def string(i, end):
        """The text up to its closing quote (or, in a template, to `${`), and where that is."""
        out = []
        while js[i] != end and not (end == "`" and js.startswith("${", i)):
            if js[i] == "\\":
                code = re.compile(r"\\(?:u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2}))").match(js, i)
                if code:
                    out.append(chr(int(next(g for g in code.groups() if g), 16)))
                    i = code.end()
                    continue
                i += 1
                out.append(escape.get(js[i], js[i]))
            else:
                out.append(js[i])
            i += 1
        return "".join(out), i

    depth = []       # the templates open around here, by how deep in braces their `${` is
    braces = 0
    while i < len(js):
        c = js[i]
        where = line + js.count("\n", 0, i)
        if c.isspace():
            i += 1
        elif js.startswith("//", i):
            i = js.index("\n", i)
        elif js.startswith("/*", i):
            i = js.index("*/", i) + 2
        elif c in "'\"`" or c == "}" and depth and depth[-1] == braces:
            if c == "}":
                depth.pop()
            text, i = string(i + 1, "`" if c == "}" else c)
            tokens.append(("text", text, where))
            if js[i] == "$":
                depth.append(braces)
                i += 1
            i += 1
        elif c == "/" and (not tokens or tokens[-1][0] == "sign" and tokens[-1][1] not in ")]}" or
                           tokens[-1][:2] == ("word", "return")):
            i = re.compile(r"/(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/\w*").match(js, i).end()
            tokens.append(("regex", "", where))
        elif c.isalnum() or c in "_$":
            word = re.compile(r"[\w$]+").match(js, i)
            tokens.append(("word", word.group(), where))
            i = word.end()
        else:
            braces += (c == "{") - (c == "}")
            tokens.append(("sign", c, where))
            i += 1
    out = []
    for n, (kind, text, where) in enumerate(tokens):
        if kind != "text":
            continue
        if n > 1 and tokens[n - 1][:2] == ("sign", "+") and tokens[n - 2][0] == "text":
            out[-1] = out[-1][0], out[-1][1] + text
        else:
            out.append((where, text))
    return out


@functools.lru_cache(None)
def sources():
    """{file: its tree}, of siboot's Python."""
    trees = {}
    for folder, _, files in os.walk(SIBOOT):
        for name in files:
            if name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    trees[os.path.relpath(os.path.join(folder, name), SIBOOT)] = ast.parse(f.read())
    return trees


def strings(node):
    """Every string in it that isn't a comparison's or a dictionary's key: [(line, text)]."""
    if isinstance(node, ast.Constant):
        return [(node.lineno, node.value)] if isinstance(node.value, str) else []
    if isinstance(node, ast.Compare):
        return []
    out = []
    for child in ast.iter_child_nodes(node):
        if not (isinstance(node, ast.Dict) and child in node.keys) and not isinstance(node, ast.Subscript):
            out += strings(child)
    return out


def words(text):
    return [w for w in text.split() if re.search(r"[^\W\d_]{2}", w)]


def said(text):
    """Whether keys have it all: whole, or each of its sentences or parts."""
    text = straight(text).strip()
    return text in ALL_KEYS or len(words(text)) < 2 or any(
        len(parts) > 1 and all(map(said, parts)) for parts in
        (text.split("\n"), text.split(" · "), re.split(r"(?<=[.!?…])\s+", text),
         re.split(r"(?<=[.!?…”)])\s+(?=[^a-z\s])", text)))


class Tables(unittest.TestCase):
    def test_every_language_has_every_text(self):
        for code in OTHERS:
            with self.subTest(code):
                self.assertEqual(set(table(code)) ^ set(KEYS), set())

    def test_each_has_the_marks_of_its_text(self):
        for code in OTHERS:
            for key, to in table(code).items():
                with self.subTest(code, key=key[:60]):
                    self.assertEqual(to, to.strip())
                    self.assertTrue(to)
                    marks, its = MARK.findall(key), MARK.findall(to)
                    self.assertEqual(sorted(m for _, m in marks), sorted(m for _, m in its))
                    self.assertEqual([n for n, _ in marks if n], [], "a key isn't numbered")
                    numbers = [int(n) for n, _ in its if n]
                    if numbers:
                        self.assertEqual(sorted(numbers), list(range(1, len(marks) + 1)))
                        self.assertEqual([marks[n - 1][1] for n in numbers], [m for _, m in its])
                    else:
                        self.assertEqual([m for _, m in marks], [m for _, m in its], "another order needs numbers")

    def test_a_key_has_straight_apostrophes(self):
        self.assertEqual([k for k in KEYS if "’" in k], [])

    def test_each_is_in_its_own_script(self):
        kana, hangul, han, cyrillic, arabic = "\u3040-\u30ff", "\uac00-\ud7a3", "\u4e00-\u9fff", "\u0400-\u04ff", "\u0600-\u06ff"
        every = (kana, hangul, han, cyrillic, arabic)
        for code, letters in (("ja", kana), ("ko", hangul), ("zh-Hans", han), ("zh-Hant", han), ("ru", cyrillic), ("ar", arabic)):
            texts = "".join(table(code).values())
            others = "".join(s for s in every if s != letters and not (code == "ja" and s == han))
            with self.subTest(code):
                self.assertGreater(len(re.findall("[%s]" % letters, texts)), 5000)
                self.assertEqual(re.findall("[%s]" % others, texts.replace("・", "")), [])

    def test_traditional_chinese_isnt_simplified(self):
        # Forms that only one of the two writes.
        simplified, traditional = "设证签装连应图标识码个开关请选择从这没将会为来发现无与对时间网络页", "設證簽裝連應圖標識碼個開關請選擇從這沒將會為來發現無與對時間網絡頁"
        self.assertEqual(re.findall("[%s]" % simplified, "".join(table("zh-Hant").values())), [])
        self.assertEqual(re.findall("[%s]" % traditional, "".join(table("zh-Hans").values())), [])

    def test_arabic_says_which_way_a_line_runs(self):
        """A line takes its direction from its first letter where the page doesn't give it one (a notice, a file's name)."""
        for key, to in table("ar").items():
            first = re.search("[A-Za-z\u0600-\u06ff\u200f%]", to)
            if first and re.search("[\u0600-\u06ff]", to):
                with self.subTest(key[:60]):
                    self.assertRegex(first.group(), "[\u0600-\u06ff\u200f]")

    def test_the_page_offers_these_languages(self):
        listed = re.search(r"const LANGUAGES = (\[\[.*?\]\]);", page(), re.S).group(1)
        self.assertEqual([tuple(x) for x in json.loads(listed.replace("'", '"'))], list(language.NAMES.items()))


class Texts(unittest.TestCase):
    """The rest of these are what goes stale: a text changed in the sources needs its key and thirteen translations."""

    def test_the_pages_are_in_the_tables(self):
        html = page()
        classes = set(re.findall(r"[a-z][a-z0-9-]*", html[html.index("<style>"):html.index("</style>")]))
        left = []
        for line, text in page_texts():
            text = straight(text).strip()
            if not (said(text) or set(text.split()) <= classes or set(re.split(r"[\s·,]+", text)) <= NAMES or
                    text in AS_THEY_ARE or re.search(r"\bpx\b|\dpx|\(\.|^M[\d.]|^[.(]|:not\(|, \.|system-ui|^use strict$", text)):
                left.append("%d: %s" % (line, text))
        self.assertEqual(left, [])

    def test_what_siboot_sends_it_is_in_the_tables(self):
        left = []
        for name, tree in sources().items():
            if name == "commands.py":       # it answers Shortcuts and the terminal, in English
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    f = node.func
                    called = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                    values = node.args + [k.value for k in node.keywords]
                    found = [s for v in values for s in strings(v)] if called in SAYS else []
                elif isinstance(node, ast.Return) and name in RETURNS and node.value is not None:
                    found = [s for s in strings(node.value) if re.match(r"[A-Z“%].*\.$", s[1], re.S)]
                else:
                    continue
                for line, text in found:
                    if text in ENGLISH:
                        continue
                    for part in re.split(r"%(?:\.\d)?[sdfr]", text.replace("%%", "%")):
                        if not said(part):
                            left.append("%s:%d: %s" % (name, line, part))
        self.assertEqual(sorted(set(left)), [])

    def test_no_table_keeps_a_text_thats_gone(self):
        """Each key is made of the sources' own strings, a few words at least from each."""
        python = [s for tree in sources().values() for n in ast.walk(tree) if isinstance(n, ast.Constant) and
                  isinstance(n.value, str) for s in re.split(r"%(?:\.\d)?[sdfr]", n.value.replace("%%", "%"))]
        there = "\n".join(straight(t) for t in [text for _, text in page_texts()] + python)

        def made(text):
            """From the longest start of it there is, and so on."""
            while text.strip():
                low, high = 0, len(text)
                while low < high:
                    middle = (low + high + 1) // 2
                    low, high = (middle, high) if text[:middle] in there else (low, middle - 1)
                if low < min(len(text), 4):
                    return False
                text = text[low:]
            return True
        gone = [key for key in KEYS if not all(made(p) for p in re.split(r"%[@#]", key))]
        self.assertEqual(gone, [])


class Page(unittest.TestCase):
    def setUp(self):
        rmtree(state.home())
        os.makedirs(state.home())

    def test_the_language_asked_for(self):
        for accept, code in (("it-IT,it;q=0.9,en;q=0.8", "it"), ("en-GB,it;q=0.9", "en"), ("de-DE,fr-CH;q=0.9", "fr"),
                             ("zh-Hant-TW", "zh-Hant"), ("zh-TW,zh;q=0.9", "zh-Hant"), ("zh-HK", "zh-Hant"), ("zh-Hans-HK", "zh-Hans"),
                             ("zh-CN", "zh-Hans"), ("zh", "zh-Hans"), ("pt-PT", "pt-BR"), ("ko", "ko"), ("nl-BE", "nl"), ("ru", "ru"),
                             ("ar-EG", "ar"), ("arn-CL", "en"),
                             ("de-DE, tr ;q=0.5", "tr"), ("de", "en"), ("*", "en"), ("", "en"), ("item", "en")):
            with self.subTest(accept):
                self.assertEqual(language.asked(accept), code)

    def test_the_page_comes_in_it(self):
        self.assertIn(b'<html lang="en" ', web.page())
        self.assertIn(b"const WORDS = {};", web.page())
        its = web.page("it-IT,it;q=0.9")
        self.assertIn(b'<html lang="it" ', its)
        words = re.search(rb"const WORDS = (\{.*?\});\n", its).group(1)
        self.assertEqual(json.loads(words), table("it"))
        self.assertNotIn(b"<", words)               # nothing in it can end the script
        self.assertNotIn(b' dir="', its.split(b">", 2)[1])
        self.assertIn(b'<html lang="ar" dir="rtl" ', web.page("ar"))
        self.assertEqual(its.count(b"</script>"), web.page().count(b"</script>"))

    def test_settings_choice_comes_first(self):
        state.save_settings(dict(state.settings(), language="ja"))
        self.assertIn(b'<html lang="ja" ', web.page("it-IT"))
        state.save_settings(dict(state.settings(), language="en"))
        self.assertIn(b"const WORDS = {};", web.page("it-IT"))
        state.save_settings(dict(state.settings(), language="xx"))
        self.assertEqual(state.settings()["language"], "")
        self.assertIn(b'<html lang="it" ', web.page("it-IT"))

    def test_safaris_page_comes_in_it_too(self):
        english, italian = web.certificate_page("", "KEY"), web.certificate_page("it", "KEY")
        self.assertIn("<h1>siboot has SideStore's certificate</h1>", english)
        self.assertIn("<h1>siboot ha il certificato di SideStore</h1>", italian)
        self.assertIn('<html lang="it">', italian)
        self.assertIn('<html lang="ar" dir="rtl">', web.certificate_page("ar", "KEY"))
        for text in (english, italian):
            self.assertIn('href="/KEY/#certs"', text)
            self.assertNotIn("%", text)


@unittest.skipUnless(shutil.which("node"), "needs Node")
class Lookup(unittest.TestCase):
    """The page's own code that finds a text in the table."""

    def tr(self, words, texts, lang="it", way=""):
        html = page()
        code = html[html.index("const LANG = "):html.index("const SAID = ")]
        run = subprocess.run(["node", "-e", """
            const {words, texts, lang, dir, code} = JSON.parse(require('fs').readFileSync(0, 'utf8'));
            const tr = new Function('WORDS', 'document', code + '; return tr;')(words, {documentElement: {lang, dir}});
            console.log(JSON.stringify(texts.map(tr)));"""],
                             input=json.dumps({"words": words, "texts": texts, "lang": lang, "dir": way, "code": code}).encode(),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr.decode())
        return json.loads(run.stdout)

    def check(self, words, cases, lang="it", way=""):
        for (text, to), got in zip(cases, self.tr(words, [text for text, _ in cases], lang, way)):
            with self.subTest(text):
                self.assertEqual(got, to)

    def test_what_changes_in_a_text_comes_back(self):
        self.check({"Install": "Installa", "%@ is installed": "%@ è installata", "%@ of %@ left": "%2$@, e ne restano %1$@",
                    "It isn't on": "Non è attivo", "Failed: %#": "Non riuscito: %#", "no answer": "nessuna risposta"}, [
            ("Install", "Installa"), ("It isn’t on", "Non è attivo"), ("It isn't on", "Non è attivo"),
            (" Install ", " Installa "), ("a.b (c) is installed", "a.b (c) è installata"), ("2 of 10 left", "10, e ne restano 2"),
            ("Failed: no answer", "Non riuscito: nessuna risposta"), ("Failed: TLS 1.2", "Non riuscito: TLS 1.2"),
            ("Something new", "Something new"), ("12", "12"), ("", "")])

    def test_several_texts_in_one(self):
        self.check({"Try again.": "Riprova.", "No answer.": "Nessuna risposta.", "One. Two.": "Uno e due.", "name": "nome",
                    "icon": "icona", "%@ tweaks": "%@ tweak", "Changed: %#": "Modifiche: %#", "Wi-Fi is on": "Wi-Fi attivo"}, [
            ("No answer. Try again.", "Nessuna risposta. Riprova."), ("One. Two. Try again.", "Uno e due. Riprova."),
            ("Unknown thing. Try again.", "Unknown thing. Riprova."), ("No answer.\nTry again.", "Nessuna risposta.\nRiprova."),
            ("Wi-Fi is on · name", "Wi-Fi attivo · nome"), ("Wi-Fi is on · 3 tweaks", "Wi-Fi attivo · 3 tweak"), ("Changed: name, icon, 2 tweaks", "Modifiche: nome, icona, 2 tweak"),
            ("name, other", "name, other")])

    def test_japanese_and_chinese_have_no_spaces_between_sentences(self):
        words = {"Try again.": "もう一度お試しください。", "No answer.": "応答なし。", "name": "名前", "icon": "アイコン"}
        self.check(words, [("No answer. Try again.", "応答なし。もう一度お試しください。"), ("name, icon", "名前、アイコン")], "ja")

    def test_arabic_has_its_own_comma(self):
        self.check({"name": "الاسم", "icon": "الأيقونة"}, [("name, icon", "الاسم، الأيقونة")], "ar", "rtl")

    def test_from_the_right_what_is_put_in_keeps_to_itself(self):
        self.check({"Call %@": "اتصال بـ %@", "%@ apps": "%@ تطبيقات"}, [
            ("Call +39 ••• ••12", "اتصال بـ \u2068+39 ••• ••12\u2069"),
            ("Example Source · 3 apps", "\u2068Example Source\u2069 · \u2068\u20683\u2069 تطبيقات\u2069")], "ar", "rtl")

    def test_every_language_says_its_own_texts(self):
        """Each key, with names for its marks, gives its translation: no other key takes it first."""
        for code in OTHERS:
            texts, wants = [], []
            for key, to in table(code).items():
                if "%#" in key:
                    continue
                names = iter("Qx%d" % n for n in range(1, 10))
                texts.append(re.sub("%@", lambda m: next(names), key))
                order = iter(range(1, 10))
                wants.append(MARK.sub(lambda m: "Qx%s" % (m.group(1) or next(order)), to))
            with self.subTest(code):
                self.assertEqual([(t, g) for t, g, w in zip(texts, self.tr(table(code), texts, code), wants) if g != w], [])


if __name__ == "__main__":
    unittest.main()

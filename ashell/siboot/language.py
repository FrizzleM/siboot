"""The page's languages, SideInstaller's thirteen and English.

siboot's texts are English, here and in web.html, and the page looks each one up as it draws it, in its language's
table: assets/lang/<code>.json, {"the English text": "its translation"}. A text that isn't there stays English, as the
log, the reports, the terminal and what Shortcuts gets always do.

In a key, `%@` stands for a part that changes (a name, a number) and comes back as it is, `%#` for one that's looked up
too (why something failed). Its translation has the same ones, numbered (`%2$@`) where they come in another order. A
text of several sentences may be one key or a key for each. Apostrophes are straight in keys, whichever siboot writes.
"""

import json
import pkgutil

# Settings' names for them. Every Portuguese is Brazilian, as in SideInstaller.
NAMES = {"en": "English", "es": "Español", "it": "Italiano", "vi": "Tiếng Việt", "fr": "Français", "zh-Hans": "简体中文",
         "zh-Hant": "繁體中文", "ja": "日本語", "ko": "한국어", "pt-BR": "Português", "tr": "Türkçe", "nl": "Nederlands",
         "ru": "Русский", "ar": "العربية"}
RIGHT_TO_LEFT = {"ar"}


def asked(accept):
    """The first of the iPhone's languages that siboot has, from its browser's Accept-Language ("it-IT,it;q=0.9")."""
    for tag in accept.split(","):
        parts = tag.split(";")[0].strip().lower().split("-")
        # Taiwan, Hong Kong and Macau write Traditional Chinese, whether or not the tag says so.
        if parts[0] == "zh" and ("hant" in parts or "hans" not in parts and {"tw", "hk", "mo"} & set(parts)):
            return "zh-Hant"
        for code in NAMES:
            if parts[0] == code.split("-")[0]:
                return code
    return "en"


def attributes(code):
    """What an <html> says of its language."""
    return 'lang="%s"%s' % (code, ' dir="rtl"' if code in RIGHT_TO_LEFT else "")


def table(code):
    if code == "en" or code not in NAMES:
        return {}
    return json.loads(pkgutil.get_data(__package__, "assets/lang/%s.json" % code))

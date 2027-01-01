"""Settings › Developer portal: what siboot asks Apple for each thing the page
does, and what the page is shown after it. Apple is a stand-in that keeps a
team's App IDs, app groups, profiles and devices, and answers the calls
(developerservices2.apple.com's plists) as it does.

    python3 -I tests/test_devportal.py"""

import base64
import datetime
import os
import plistlib
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_tools import Case  # noqa: E402
from siboot import app as app_mod, http, web  # noqa: E402
from siboot.apple import gsa, portal  # noqa: E402

UDID = "00008140-001122334455001C"
OTHER = "00008030-00AABBCCDDEE002E"
SOON = datetime.datetime(2030, 1, 2, 3, 4, 5)


class Answer:
    def __init__(self, body, status=200):
        self.body, self.status, self.ok = body, status, status == 200

    def read(self):
        return self.body


class Apple:
    """One team at developerservices2.apple.com."""

    def __init__(self):
        self.asked = []             # (call, what was sent with it)
        self.refuse = {}            # call -> (code, Apple's words)
        self.down = False
        self.free = True
        self.left = 8
        self.app_ids = [self.app_id("A1", "com.example.one", "One", {"APG3427HIY": True, "push": False,
                                                                     "dataProtection": "", "inAppPurchase": True}),
                        self.app_id("A2", "com.example.two", "Two", {"gameCenter": True})]
        self.groups = [{"applicationGroup": "G1", "identifier": "group.com.example.one", "name": "One"},
                       {"applicationGroup": "G2", "identifier": "group.com.example.two", "name": "Two"}]
        self.given = {"A1": ["group.com.example.one"]}
        self.profiles = [self.listed("P1", "iOS Team Provisioning Profile: com.example.one", self.app_ids[0], True),
                         self.listed("P2", "By hand", self.app_ids[1], False)]
        self.devices = [{"deviceId": "D1", "deviceNumber": UDID.replace("-", "").lower(), "name": "My iPhone",
                         "deviceClass": "iphone", "status": "c"},
                        {"deviceId": "D2", "deviceNumber": OTHER, "name": "Old", "deviceClass": "ipad", "status": "r"}]

    @staticmethod
    def app_id(id, identifier, name, features):
        return {"appIdId": id, "identifier": identifier, "name": name, "features": features, "expirationDate": SOON}

    @staticmethod
    def listed(id, name, app, managed):
        return {"provisioningProfileId": id, "name": name, "UUID": "UUID-" + id, "type": "iOS Development",
                "appId": app, "isTeamProfile": managed, "dateExpire": SOON if managed else "2030-01-02T03:04:05Z"}

    def post(self, url, headers=None, body=b""):
        call = url.split("/QH65B2/")[1].split(".action")[0]
        sent = plistlib.loads(body)
        for k in ("clientId", "protocolVersion", "requestId", "userLocale"):
            sent.pop(k)
        self.asked.append((call, {k: v for k, v in sent.items() if k != "teamId"}))
        if self.down:
            raise http.HttpError("connection reset")
        if call in self.refuse:
            code, words = self.refuse[call]
            return Answer(plistlib.dumps({"resultCode": code, "userString": words}))
        assert call == "listTeams" or sent["teamId"] == "TEAM123456", sent
        return Answer(plistlib.dumps(dict(getattr(self, call.split("/")[-1])(sent) or {}, resultCode=0)))

    def last(self, *without):
        """The last thing asked that wasn't a list."""
        return next(x for x in reversed(self.asked) if not x[0].startswith("ios/list"))

    def listTeams(self, _):
        kinds = [{"name": "Xcode Free Provisioning Program" if self.free else "Apple Developer Program"}]
        return {"teams": [{"teamId": "TEAM123456", "name": "Test", "type": "Individual", "memberships": kinds}]}

    def listAppIds(self, _):
        return {"appIds": self.app_ids, "maxQuantity": 10, "availableQuantity": self.left}

    def listProvisioningProfiles(self, sent):
        assert sent["includeTeamProfiles"] is True
        return {"provisioningProfiles": self.profiles}

    def listAllDevelopmentCerts(self, _):
        return {"certificates": []}

    def listApplicationGroups(self, _):
        return {"applicationGroupList": self.groups}

    def listDevices(self, _):
        return {"devices": self.devices}

    def addAppId(self, sent):
        self.app_ids.append(self.app_id("A3", sent["identifier"], sent["name"], {}))
        return {"appId": self.app_ids[-1]}

    def updateAppId(self, sent):
        app = next(a for a in self.app_ids if a["appIdId"] == sent["appIdId"])
        app["features"].update({k: v for k, v in sent.items() if k not in ("appIdId", "teamId")})
        return {"appId": app}

    def deleteAppId(self, sent):
        self.app_ids = [a for a in self.app_ids if a["appIdId"] != sent["appIdId"]]

    def assignApplicationGroupToAppId(self, sent):
        assert isinstance(sent["applicationGroups"], list)
        self.given[sent["appIdId"]] = [g["identifier"] for g in self.groups
                                       if g["applicationGroup"] in sent["applicationGroups"]]

    def downloadTeamProvisioningProfile(self, sent):
        p = {"Entitlements": {"com.apple.security.application-groups": self.given.get(sent["appIdId"], [])}}
        return {"provisioningProfile": {"encodedProfile": b"cms" + plistlib.dumps(p) + b"cms"}}

    def downloadProvisioningProfile(self, sent):
        return {"provisioningProfile": {"encodedProfile": b"profile " + sent["provisioningProfileId"].encode()}}

    def deleteProvisioningProfile(self, sent):
        self.profiles = [p for p in self.profiles if p["provisioningProfileId"] != sent["provisioningProfileId"]]

    def addApplicationGroup(self, sent):
        self.groups.append({"applicationGroup": "G3", "identifier": sent["identifier"], "name": sent["name"]})
        return {"applicationGroup": self.groups[-1]}

    def updateApplicationGroup(self, sent):
        next(g for g in self.groups if g["applicationGroup"] == sent["applicationGroup"])["name"] = sent["name"]

    def deleteApplicationGroup(self, sent):
        self.groups = [g for g in self.groups if g["applicationGroup"] != sent["applicationGroup"]]

    def addDevice(self, sent):
        self.devices.append({"deviceId": "D3", "deviceNumber": sent["deviceNumber"], "name": sent["name"], "status": "c"})

    def updateDevice(self, sent):
        next(d for d in self.devices if d["deviceNumber"] == sent["deviceNumber"])["name"] = sent["name"]

    def deleteDevice(self, sent):
        next(d for d in self.devices if d["deviceNumber"] == sent["deviceNumber"])["status"] = "r"


class Headers:
    pairs = staticmethod(lambda: [])


class Session:
    """GrandSlam's part in a portal call: its headers and connection."""

    def __init__(self, apple):
        self.http = apple

    portal_headers = lambda self: Headers
    base_headers = lambda self, as_json: {}


def stand_in(app, apple):
    """`app`, signed in, with Apple stood in for."""
    account = gsa.Account("a@example.com", xcode_token="t")
    account.save()
    app.apple = lambda: (Session(apple), account)
    app._show_accounts()


class Portal(Case):
    def setUp(self):
        super().setUp()
        self.at = Apple()
        stand_in(self.siboot, self.at)

    def do(self, action, **r):
        """An action from the page, once its task has ended."""
        self.assertEqual(self.act(action, **r), {"ok": True})
        task = self.ended()
        self.state = self.siboot.snapshot()
        return task

    def done(self, action, **r):
        task = self.do(action, **r)
        self.assertEqual(task["error"], "")
        return task["result"]

    def refused(self, action, **r):
        task = self.do(action, **r)
        self.assertEqual(task["result"], "")
        return task["error"]

    def names(self, part, key="name"):
        return [x[key] for x in (self.state["app_ids"] if part == "app_ids" else self.state["portal"][part])]


class Lists(Portal):
    def test_everything_the_team_has(self):
        self.done("portal")
        s = self.state
        self.assertEqual(s["app_ids"][0], {"id": "A1", "identifier": "com.example.one", "name": "One",
                                           "expires": 1893553445, "capabilities": ["App Groups", "In-App Purchase"],
                                           "grouped": True, "user": None})
        self.assertEqual((s["app_ids"][1]["capabilities"], s["app_ids"][1]["grouped"]), (["Game Center"], False))
        self.assertEqual(s["portal"]["groups"][0], {"id": "G1", "identifier": "group.com.example.one", "name": "One"})
        self.assertEqual(s["portal"]["profiles"], [
            {"id": "P1", "name": "iOS Team Provisioning Profile: com.example.one", "uuid": "UUID-P1",
             "identifier": "com.example.one", "kind": "iOS Development", "managed": True, "expires": 1893553445},
            {"id": "P2", "name": "By hand", "uuid": "UUID-P2", "identifier": "com.example.two",
             "kind": "iOS Development", "managed": False, "expires": 1893553445}])
        self.assertEqual([(d["name"], d["disabled"]) for d in s["portal"]["devices"]], [("My iPhone", False), ("Old", True)])
        self.assertEqual((s["certs"], s["portal"]["left"], s["portal"]["refused"]), ([], 8, {}))
        self.assertEqual(s["account"]["team_name"], "Test")

    def test_a_paid_team_has_no_weekly_limit(self):
        self.at.free = False
        self.done("portal")
        self.assertIsNone(self.state["portal"]["left"])

    def test_one_list_refused_leaves_the_others(self):
        self.at.refuse["ios/listProvisioningProfiles"] = (1200, "Not for free teams.")
        self.done("portal")
        self.assertEqual(self.state["portal"]["refused"], {"profiles": "Not for free teams. (Apple code 1200)"})
        self.assertIsNone(self.state["portal"]["profiles"])
        self.assertEqual(self.names("groups"), ["One", "Two"])
        # Allowed again, it's there and no longer said to be refused.
        self.at.refuse.clear()
        self.done("portal")
        self.assertEqual((len(self.state["portal"]["profiles"]), self.state["portal"]["refused"]), (2, {}))

    def test_all_refused_is_one_error(self):
        for call in ("listAppIds", "listProvisioningProfiles", "listAllDevelopmentCerts", "listApplicationGroups", "listDevices"):
            self.at.refuse["ios/" + call] = (1100, "Your session has expired. Please log in.")
        self.assertEqual(self.refused("portal"), "Your session has expired. Please log in. (Apple code 1100)")
        self.assertIsNone(self.state["app_ids"])

    def test_no_connection_is_said_once(self):
        self.done("portal")
        self.at.down = True
        self.assertIn("lost the connection to Apple", self.refused("portal"))
        self.assertEqual(self.names("groups"), ["One", "Two"])          # what was read stays

    def test_the_page_loads_it_by_itself(self):
        self.at.down = True
        self.assertEqual(self.act("portal", auto=True), {"ok": True})
        self.assertIsNone(self.ended())                                 # nobody asked for it: no error
        self.at.down = False
        self.act("portal", auto=True)
        self.ended()
        self.assertEqual(len(self.siboot.snapshot()["portal"]["devices"]), 2)

    def test_the_tools_share_its_lists(self):
        self.done("app_ids")
        self.assertEqual(self.names("app_ids"), ["One", "Two"])
        self.assertEqual(self.state["app_ids"][0]["capabilities"], ["App Groups", "In-App Purchase"])

    def test_gone_with_the_apple_id_and_with_the_team(self):
        for leave in ("sign_out", "forget_team"):
            self.done("portal")
            self.assertEqual(self.act(leave), {"ok": True})
            s = self.siboot.snapshot()
            self.assertEqual((s["portal"], s["app_ids"], s["certs"]), (None, None, None), leave)


class Changes(Portal):
    def setUp(self):
        super().setUp()
        self.done("portal")
        self.at.asked = []

    def test_an_app_id(self):
        self.assertEqual(self.done("add_app_id", name="Tom's app", identifier=" com.example.three "),
                         "Registered “com.example.three”.")
        # Apple takes letters, digits and spaces in a name.
        self.assertEqual(self.at.asked, [("ios/addAppId", {"identifier": "com.example.three", "name": "Tom s app"}),
                                         ("ios/listAppIds", {})])
        self.assertEqual(self.names("app_ids", "identifier"), ["com.example.one", "com.example.two", "com.example.three"])
        self.assertEqual(self.done("delete_app_id", id="A2"), "Deleted “com.example.two”.")
        self.assertEqual(self.at.last(), ("ios/deleteAppId", {"appIdId": "A2"}))
        self.assertEqual(self.names("app_ids"), ["One", "Tom s app"])

    def test_what_apple_neednt_be_asked(self):
        for action, sent, words in (
                ("add_app_id", {"name": "X", "identifier": "nodots"}, "looks like com.example.app"),
                ("add_app_id", {"name": "X", "identifier": "com.example.*"}, "looks like com.example.app"),
                ("delete_app_id", {"id": "gone"}, "isn't in the list any more"),
                ("delete_app_id", {}, "isn't in the list any more"),
                ("add_group", {"name": "X", "identifier": "com.example"}, "starts with “group.”"),
                ("set_groups", {"id": "A2", "groups": ["group.unknown"]}, "isn't in the list any more"),
                ("rename_group", {"id": "G1", "name": " "}, "Type a name"),
                ("add_device", {"name": "X", "udid": "1234"}, "isn't a UDID"),
                ("rename_device", {"udid": OTHER, "name": ""}, "Type a name")):
            self.assertIn(words, self.refused(action, **sent), action)
        self.assertEqual(self.at.asked, [])

    def test_apples_refusal_is_said(self):
        self.at.refuse["ios/addAppId"] = (9400, "An App ID with Identifier 'com.example.x' is not available.")
        self.assertEqual(self.refused("add_app_id", name="X", identifier="com.example.x"),
                         "An App ID with Identifier 'com.example.x' is not available. (Apple code 9400)")
        self.assertEqual(self.names("app_ids"), ["One", "Two"])

    def test_a_change_stays_when_only_the_list_is_lost(self):
        self.at.refuse["ios/listApplicationGroups"] = (500, "Later.")
        self.assertEqual(self.done("delete_group", id="G1"), "Deleted “group.com.example.one”.")
        self.assertIsNone(self.state["portal"]["groups"])               # to load again, not a list that's wrong
        self.at.refuse["ios/listAppIds"] = (500, "Later.")
        self.assertEqual(self.done("delete_app_id", id="A1"), "Deleted “com.example.one”.")
        self.assertIsNone(self.state["app_ids"])

    def test_the_groups_an_app_id_has_are_read_before_theyre_replaced(self):
        self.assertEqual(self.state["portal"]["assigned"], {})
        self.done("read_groups", id="A1")
        self.assertEqual(self.at.asked, [("ios/downloadTeamProvisioningProfile", {"appIdId": "A1"})])
        self.assertEqual(self.state["portal"]["assigned"], {"A1": ["group.com.example.one"]})
        self.assertIn("“One” has 2 app groups now", self.done(
            "set_groups", id="A1", groups=["group.com.example.two", "group.com.example.one"]))
        # App Groups is on already: only the groups are sent, by the portal's ids.
        self.assertEqual(self.at.asked[1:], [("ios/assignApplicationGroupToAppId", {
            "appIdId": "A1", "applicationGroups": ["G2", "G1"]}), ("ios/listAppIds", {})])
        self.assertEqual(self.state["portal"]["assigned"], {"A1": ["group.com.example.one", "group.com.example.two"]})
        self.assertIn("“One” has no app group now", self.done("set_groups", id="A1", groups=[]))
        self.assertEqual(self.at.given["A1"], [])
        # A list loaded anew knows nothing of them.
        self.done("portal")
        self.assertEqual(self.state["portal"]["assigned"], {})

    def test_app_groups_is_turned_on_for_the_first_one(self):
        self.assertIn("“Two” has 1 app group now", self.done("set_groups", id="A2", groups=["group.com.example.two"]))
        self.assertEqual(self.at.asked[:2], [
            ("ios/updateAppId", {"appIdId": "A2", "APG3427HIY": True}),
            ("ios/assignApplicationGroupToAppId", {"appIdId": "A2", "applicationGroups": ["G2"]})])
        self.assertTrue(self.state["app_ids"][1]["grouped"])

    def test_profiles(self):
        self.assertEqual(self.done("delete_profile", id="P2"), "Deleted “By hand”.")
        self.assertEqual(self.at.last(), ("ios/deleteProvisioningProfile", {"provisioningProfileId": "P2"}))
        self.assertEqual(self.names("profiles", "id"), ["P1"])

    def test_all_profiles_at_once(self):
        self.at.profiles.append(self.at.listed("P3", "Another", self.at.app_ids[0], False))
        self.done("portal")
        self.assertEqual(self.done("delete_profiles"), "Deleted 3 profiles.")
        self.assertEqual(self.names("profiles"), [])
        self.at.profiles = [self.at.listed("P4", "Kept", self.at.app_ids[0], True)]
        self.done("portal")
        self.at.refuse["ios/deleteProvisioningProfile"] = (35, "No.")
        self.assertEqual(self.refused("delete_profiles"), "No. (Apple code 35)")

    def test_profiles_as_files(self):
        r = self.act("profile", id="P2")
        self.assertEqual((r["ok"], r["file"]["name"], base64.b64decode(r["file"]["data"])),
                         (True, "By hand.mobileprovision", b"profile P2"))
        # A name with a colon and slashes makes no path.
        self.assertEqual(self.act("profile", id="P1")["file"]["name"],
                         "iOS Team Provisioning Profile- com.example.one.mobileprovision")
        r = self.act("app_profile", id="A1")
        self.assertEqual(r["file"]["name"], "com.example.one.mobileprovision")
        self.assertIn(b"application-groups", base64.b64decode(r["file"]["data"]))
        self.assertFalse(self.act("profile", id="gone")["ok"])
        # Files shows it once it's saved.
        said = self.act("save_file", name=r["file"]["name"], data=r["file"]["data"])["message"]
        self.assertIn("siboot › com.example.one.mobileprovision", said)

    def test_app_groups(self):
        self.assertEqual(self.done("add_group", name="Three", identifier="group.com.example.three"),
                         "Added “group.com.example.three”.")
        self.assertEqual(self.at.last(), ("ios/addApplicationGroup", {"identifier": "group.com.example.three",
                                                                      "name": "Three"}))
        self.done("rename_group", id="G1", name="First")
        self.assertEqual(self.at.last(), ("ios/updateApplicationGroup", {
            "applicationGroup": "G1", "identifier": "group.com.example.one", "name": "First"}))
        self.done("delete_group", id="G2")
        self.assertEqual(self.at.last(), ("ios/deleteApplicationGroup", {"applicationGroup": "G2"}))
        self.assertEqual(self.names("groups"), ["First", "Three"])

    def test_devices(self):
        self.assertEqual(self.done("add_device", name="iPad", udid=" 00008030-00AABBCCDDEE003F ", kind="ios"),
                         "Registered “iPad”.")
        self.assertEqual(self.at.last(), ("ios/addDevice", {"deviceNumber": "00008030-00AABBCCDDEE003F", "name": "iPad",
                                                            "DTDK_Platform": "ios"}))
        self.done("add_device", name="TV", udid="a" * 40, kind="tv")
        self.assertEqual(self.at.last()[1], {"deviceNumber": "a" * 40, "name": "TV", "DTDK_Platform": "tvos",
                                             "subPlatform": "tvOS"})
        self.done("rename_device", udid=OTHER, name="Older")
        self.assertEqual(self.at.last(), ("ios/updateDevice", {"deviceNumber": OTHER, "deviceId": "D2", "name": "Older",
                                                               "status": "r"}))
        # Apple keeps a removed one listed, disabled.
        self.assertEqual(self.done("delete_device", udid="00008030-00AABBCCDDEE003F"), "Removed “iPad”.")
        self.assertEqual(self.at.last(), ("ios/deleteDevice", {"deviceNumber": "00008030-00AABBCCDDEE003F",
                                                               "deviceId": "D3"}))
        self.assertEqual([d["disabled"] for d in self.state["portal"]["devices"]], [False, True, True, False])

    def test_an_install_still_finds_its_device_and_group(self):
        p = self.siboot.portal(self.siboot.apple())
        p.ensure_device("TEAM123456", UDID, "My iPhone")        # Apple's, written without the hyphen
        self.assertEqual(self.at.asked, [("ios/listDevices", {})])
        self.assertEqual(p.group_ids("TEAM123456", ["group.com.new", "group.com.example.two"]),
                         {"group.com.new": "G3", "group.com.example.two": "G2"})
        self.assertEqual(self.at.last()[1]["name"], "siboot group com new")
        self.at.refuse["ios/addApplicationGroup"] = (35, "No groups.")
        self.assertEqual(p.group_ids("TEAM123456", ["group.com.newer", "group.com.example.two"]),
                         {"group.com.example.two": "G2"}, "one the team refuses leaves the others")

    def test_a_cancelled_one_shows_nothing(self):
        slow = self.at.listDevices

        def listDevices(sent):
            time.sleep(0.3)
            return slow(sent)

        self.at.listDevices = listDevices
        self.act("rename_device", udid=OTHER, name="Older")
        self.until(lambda: self.at.asked, "the first call")
        self.siboot.cancel_task()
        self.siboot.i["portal"] = None              # signed out meanwhile, say
        self.until(lambda: not self.siboot.busy(), "its end")
        self.assertIsNone(self.siboot.snapshot()["portal"])


class Names(unittest.TestCase):
    def test_every_change_has_its_method_and_takes_what_the_page_sends(self):
        import inspect
        from siboot import devportal
        for name, (_, fields) in devportal.CHANGES.items():
            takes = list(inspect.signature(getattr(devportal.Developer, name)).parameters)
            self.assertEqual(len(takes), 3 + len(fields), name)

    def test_the_page_asks_only_for_what_there_is(self):
        """Every action web.html sends is one siboot knows."""
        import re
        from siboot import devportal
        page = web.page().decode()
        with open(web.__file__, encoding="utf-8") as f:
            known = set(re.findall(r'a == "(\w+)"', f.read())) | set(devportal.CHANGES) | {"devmode_show", "devmode_on"}
        asked = set(re.findall(r"\b(?:act|askFile)\('(\w+)'", page))
        self.assertGreater(len(asked), 40)
        self.assertEqual(asked - known, set())

    def test_capabilities(self):
        self.assertEqual(portal.capabilities({"push": True, "dataProtection": "complete", "homeKit": False, "iCloud": "off",
                                              "cloudKitVersion": 1, "UNKNOWN": True}), ["Data Protection", "Push Notifications"])


if __name__ == "__main__":
    unittest.main()

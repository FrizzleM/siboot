"""Apple sign-in against a scripted GrandSlam: the SRP exchange
(s2k and s2k_fo, session data keyed on S or H(S)), what Apple's Status asks
for next (a code from the devices or by phone, hsc 409, `au=repair` for an
Apple ID without a second factor), the second factor's ways (texts and calls
per trusted number, the devices, again; nowhere to send one), and the
GrandSlam client against the rootshell build's Rust code (ORACLE, as in test_pairing.py).

    python3 -I tests/test_apple.py"""

import hashlib
import hmac
import json
import os
import plistlib
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402,F401  (a scratch SIBOOT_HOME)
from siboot import crypto, srp  # noqa: E402
from siboot.apple import gsa  # noqa: E402

ORACLE = os.environ.get("ORACLE")


class Headers:
    routing_info = "17106176"

    def cpd(self):
        return {"bootstrap": True}

    def pairs(self):
        return [("X-Apple-I-MD", "x")]


class Response:
    def __init__(self, status, body=b""):
        self.status, self.body = status, body
        self.ok = 200 <= status < 300

    def read(self):
        return self.body


class Apple:
    """GrandSlam's two SRP requests, and the second factor's endpoints."""

    def __init__(self, password, status=None, protocol="s2k", key_on_hash=False, numbers=(), no_devices=False):
        self.password, self.status, self.protocol, self.key_on_hash = password, status or {}, protocol, key_on_hash
        self.numbers, self.no_devices = list(numbers), no_devices
        self.calls, self.code, self.refuse_send = [], "123456", None
        self.http = self

    # GrandSlam (gsa.GrandSlam's interface)
    def url(self, key):
        return "https://gsa.example/" + key

    def headers(self):
        return Headers()

    def base_headers(self, as_json):
        return {}

    def plist_post(self, url, body):
        r = body["Request"]
        if r["o"] == "init":
            self.email = r["u"]
            self.salt, iterations = os.urandom(16), 1000
            digest = hashlib.sha256(self.password.encode()).digest()
            pin = digest.hex().encode() if self.protocol == "s2k_fo" else digest
            x = srp.x_without_user(srp.GRANDSLAM, self.salt, hashlib.pbkdf2_hmac("sha256", pin, self.salt,
                                                                                  iterations, 32))
            self.server = srp.Server(srp.GRANDSLAM, self.email.encode(), self.salt, x)
            self.a = r["A2k"]
            return {"s": self.salt, "B": self.server.public(), "i": iterations, "c": "c-value", "sp": self.protocol,
                    "Status": {"ec": 0}}
        session = self.server.process(self.a)
        if r["M1"] != session.client_proof:
            return {"Status": {"ec": -20101, "em": "Your Apple ID or password was entered incorrectly."}}
        base = hashlib.sha256(session.premaster).digest() if self.key_on_hash else session.premaster
        key = hmac.new(base, b"extra data key:", hashlib.sha256).digest()
        iv = hmac.new(base, b"extra data iv:", hashlib.sha256).digest()[:16]
        spd = plistlib.dumps({"adsid": "000123", "GsIdmsToken": "token", "fn": "Test"})
        return {"M2": session.server_proof, "spd": crypto.aes_cbc(key, iv, crypto.pkcs7_pad(spd), True),
                "Status": dict({"ec": 0}, **self.status)}

    # The second factor's endpoints (gs.http)
    def get(self, url, headers=None):
        self.calls.append(("GET", url, None))
        if url == "https://gsa.apple.com/auth":
            return Response(200, json.dumps({"trustedPhoneNumbers": [
                {"id": i, "numberWithDialCode": shown, "pushMode": "voice" if calls else "sms"}
                for i, shown, calls in self.numbers], "noTrustedDevices": self.no_devices}).encode())
        if url.endswith("trustedDeviceSecondaryAuth"):
            return Response(200)
        if url.endswith("validateCode"):
            ok = headers["security-code"] == self.code
            return Response(200, plistlib.dumps({"Status": {"ec": 0 if ok else -21669}}))
        raise AssertionError(url)

    def put(self, url, headers=None, json=None):
        self.calls.append(("PUT", url, json))
        number = json["phoneNumber"]["id"]
        if self.refuse_send:
            return Response(self.refuse_send, b"")
        if number not in [n[0] for n in self.numbers]:
            return Response(412, _json({"trustedPhoneNumbers": [{"id": self.numbers[0][0]}]}))
        return Response(200, b"{}")

    def post(self, url, headers=None, json=None):
        self.calls.append(("POST", url, json))
        if json["securityCode"]["code"] == self.code:
            return Response(200, b"{}")
        return Response(400, _json({"serviceErrors": [{"code": "-21669", "message": "Incorrect code"}]}))


def _json(v):
    return json.dumps(v).encode()


class SignIn(unittest.TestCase):
    def login(self, apple, password="right"):
        return gsa.srp_login(apple, "a@example.com", password)

    def test_logged_in_and_the_session_data(self):
        for protocol in ("s2k", "s2k_fo"):
            for key_on_hash in (False, True):
                stage = self.login(Apple("right", protocol=protocol, key_on_hash=key_on_hash))
                self.assertEqual(stage[0], "logged_in")
                self.assertEqual(stage[1]["adsid"], "000123")

    def test_wrong_password(self):
        with self.assertRaises(gsa.WrongPassword):
            self.login(Apple("right"), "wrong")

    def test_what_comes_next(self):
        self.assertEqual(self.login(Apple("right", {"au": "trustedDeviceSecondaryAuth"}))[::2],
                         ("devices", False))
        self.assertEqual(self.login(Apple("right", {"au": "secondaryAuth"}))[0], "phone")
        self.assertEqual(self.login(Apple("right", {"hsc": 409}))[::2], ("devices", True))
        # An Apple ID with no second factor: au=repair is signed in, even with hsc 409 (main 1.2.x's fix).
        self.assertEqual(self.login(Apple("right", {"au": "repair", "hsc": 409}))[0], "logged_in")

    @unittest.skipUnless(ORACLE, "no oracle")
    def test_grandslam_client_against_the_rust_code(self):
        salt, password = os.urandom(16), hashlib.sha256(b"pw").digest()
        x = srp.x_without_user(srp.GRANDSLAM, salt, password)
        server = srp.Server(srp.GRANDSLAM, b"a@example.com", salt, x)
        a_hex, m1_hex = subprocess.check_output(
            [ORACLE, "gsclient", salt.hex(), server.public().hex(), "a@example.com", password.hex()],
            text=True).split()
        self.assertEqual(server.process(bytes.fromhex(a_hex)).client_proof.hex(), m1_hex)


class SecondFactor(unittest.TestCase):
    NUMBERS = [(1, "+90 ••• •• 12", False), (3, "+1 ••• 77", True)]

    def run_with(self, apple, answers, by_phone=False, sent=False):
        asked = []

        def ask(prompt):
            asked.append(prompt)
            return answers.pop(0) if answers else None

        gsa.second_factor(apple, {"adsid": "1", "GsIdmsToken": "t"}, by_phone, sent, ask)
        return asked

    def test_ways_offered(self):
        apple = Apple("x", numbers=self.NUMBERS)
        asked = self.run_with(apple, ["123456"])
        labels = [label for _, label in asked[0].options]
        self.assertEqual(labels, ["Text +90 ••• •• 12", "Call +90 ••• •• 12", "Call +1 ••• 77",
                                  "Send it to my Apple devices", "Send the code again"])
        self.assertIn("Apple devices", asked[0].message)
        self.assertEqual(apple.calls[-1][0], "GET")       # validated with the devices

    def test_another_way_then_the_code(self):
        apple = Apple("x", numbers=self.NUMBERS)
        asked = self.run_with(apple, ["call:3", "123456"])
        self.assertIn("Apple is calling +1 ••• 77", asked[1].message)
        self.assertEqual(apple.calls[-2][2], {"phoneNumber": {"id": 3}, "mode": "voice"})
        self.assertEqual(apple.calls[-1][2]["mode"], "voice")

    def test_wrong_code_then_right(self):
        apple = Apple("x", numbers=self.NUMBERS)
        asked = self.run_with(apple, ["text:1", "654321", "123456"], by_phone=False)
        self.assertTrue(asked[2].message.startswith("That code was wrong."))

    def test_by_phone_texts_the_first_number_that_takes_texts(self):
        apple = Apple("x", numbers=[(3, "+1 ••• 77", True), (5, "+44 ••• 01", False)])
        asked = self.run_with(apple, ["123456"], by_phone=True)
        self.assertEqual(apple.calls[1][2], {"phoneNumber": {"id": 5}, "mode": "sms"})
        self.assertIn("texted to +44 ••• 01", asked[0].message)

    def test_412_names_the_number_apple_has(self):
        apple = Apple("x", numbers=[(4, "+90 ••• 44", False)])
        self.run_with(apple, ["text:9", "123456"])
        puts = [c[2]["phoneNumber"]["id"] for c in apple.calls if c[0] == "PUT"]
        self.assertEqual(puts, [9, 4])

    def test_nowhere_to_send_a_code(self):
        with self.assertRaises(gsa.NoCode):
            self.run_with(Apple("x", no_devices=True), [])

    def test_refused_before_a_choice_is_nocode_after_one_a_hint(self):
        apple = Apple("x", numbers=self.NUMBERS)
        apple.refuse_send = 403
        with self.assertRaises(gsa.NoCode):
            self.run_with(apple, [], by_phone=True)
        apple = Apple("x", numbers=self.NUMBERS)
        apple.refuse_send = 403
        asked = self.run_with(apple, ["text:1", "123456"])
        self.assertTrue(asked[1].message.startswith("Apple did not send it that way (HTTP 403)"))

    def test_cancel(self):
        with self.assertRaises(gsa.Cancelled):
            self.run_with(Apple("x", numbers=self.NUMBERS), [])


if __name__ == "__main__":
    unittest.main()

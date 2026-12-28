import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from siboot import install  # noqa: E402

APP = types.SimpleNamespace(ipa="x.ipa", bundle_id="a.b.TEAM", install_id="new")


def listing(install_id):
    return [{"CFBundleIdentifier": "a.b.TEAM", "SibootInstallID": install_id}]


@mock.patch.object(install, "CONFIRM_WAIT", 0.05)
@mock.patch.object(install, "CONFIRM_EVERY", 0.01)
@mock.patch.object(install.services, "install", side_effect=install.services.Dropped("reset"))
class Confirm(unittest.TestCase):
    def run_it(self, apps):
        with mock.patch.object(install.services, "installed_apps", side_effect=apps):
            self.assertEqual(install.install("link", APP, lambda *a: None), "link")

    def test_installed_despite_the_drop(self, _):
        self.run_it([OSError("not yet"), listing("old"), listing("new")])

    def test_an_earlier_install_does_not_count(self, _):
        with self.assertRaisesRegex(install.InstallError, "couldn't confirm"):
            self.run_it(lambda s: listing("old"))

    def test_cancel_ends_the_wait(self, _):
        def status(*a):
            raise KeyboardInterrupt

        with mock.patch.object(install.services, "installed_apps") as apps:
            with self.assertRaises(KeyboardInterrupt):
                install.install("link", APP, status)
        apps.assert_not_called()


if __name__ == "__main__":
    unittest.main()

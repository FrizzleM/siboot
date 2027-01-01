"""Settings › Developer portal, as SideStore has it: what the team has at
Apple (App IDs, provisioning profiles, certificates, app groups, devices), and
changes to it. Certificates are changed in Tools › Certificates.

Every change is one of the page's tasks. It asks Apple, whose own words are
shown when it refuses, then that list is read again. The App IDs and the
certificates are the lists Tools › Entitlements and Tools › Certificates show;
the rest is the state's `portal`."""

import base64
import re

from .apple import portal
from .log import line as log
from .sign import bundle

# The lists, in the order they're read, by what the status line calls them.
PARTS = {"app_ids": "App IDs", "profiles": "provisioning profiles", "certs": "certificates", "groups": "app groups",
         "devices": "devices"}

# What the page can change: the task's title, and what the page sends for it,
# which the method of that name takes.
CHANGES = {
    "add_app_id": ("Registering the App ID", ("identifier", "name")),
    "delete_app_id": ("Deleting the App ID", ("id",)),
    "read_groups": ("Reading its app groups", ("id",)),
    "set_groups": ("Setting its app groups", ("id", "groups")),
    "delete_profile": ("Deleting the profile", ("id",)),
    "delete_profiles": ("Deleting the profiles", ()),
    "add_group": ("Adding the app group", ("identifier", "name")),
    "rename_group": ("Renaming the app group", ("id", "name")),
    "delete_group": ("Deleting the app group", ("id",)),
    "add_device": ("Registering the device", ("udid", "name", "kind")),
    "rename_device": ("Renaming the device", ("udid", "name")),
    "delete_device": ("Removing the device", ("udid",)),
}

NONE = {"profiles": None, "groups": None, "devices": None, "left": None, "assigned": {}, "refused": {}}
UDID = re.compile("[0-9A-Fa-f]{40}|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}")


class Refused(ValueError):
    """What Apple needn't be asked: said by siboot itself."""


class Developer:
    def __init__(self, app):
        self.app = app

    # ------------------------------------------------------------ the lists

    def _signed_in(self):
        apple = self.app.apple()
        return self.app.portal(apple), self.app.team(apple)

    def _keep(self, **parts):
        """Shows what was read, unless its task was cancelled (App._keep)."""
        with self.app.lock:
            self.app._keep(portal=dict(self.app.i["portal"] or NONE, **parts))

    def _listed(self, part, key, value):
        """One entry of a list the page shows."""
        with self.app.lock:
            entries = self.app.i["app_ids"] if part == "app_ids" else (self.app.i["portal"] or NONE)[part]
        found = next((e for e in entries or [] if e[key] == value), None)
        if not value or found is None:
            raise Refused("It isn't in the list any more. Reload it.")
        return found

    def read(self, part, p, team):
        """One list from Apple."""
        self.app.status("Reading the %s" % PARTS[part])
        if part == "app_ids":
            listed, left = p.app_ids_and_room(team.id)
            # `user`: the app on this iPhone it belongs to, "" when it's free; None when that isn't known.
            users = self.app.users_of(team.id, [a.identifier for a in listed])
            self.app._keep(app_ids=[{"id": a.id, "identifier": a.identifier, "name": a.name, "expires": a.expires,
                                     "capabilities": portal.capabilities(a.features),
                                     "grouped": a.features.get(portal.APP_GROUPS) is True,
                                     "user": users.get(a.identifier)} for a in listed])
            self._keep(left=left if team.free else None)
        elif part == "certs":
            self.app._keep(certs=[c.json() for c in p.certificate_list(team.id)])
        else:
            self._keep(**{part: getattr(p, part)(team.id)})

    def load(self):
        """All of them. A list Apple refuses this team is said in its place,
        with the others shown."""
        p, team = self._signed_in()
        refused, first = {}, None
        for part in PARTS:
            try:
                self.read(part, p, team)
            except portal.Lost:
                raise
            except portal.PortalError as e:
                log("portal: the %s: %s" % (PARTS[part], e))
                refused[part], first = str(e), first or e
        if len(refused) == len(PARTS):
            raise first         # an expired session, say
        self._keep(refused=refused, assigned={})
        return ""

    def _again(self, part, p, team):
        """The list after a change. Apple has made it: one that can't be read
        again doesn't undo it, it's only no longer known here."""
        try:
            self.read(part, p, team)
        except portal.PortalError as e:
            log("portal: the %s couldn't be read again after the change: %s" % (PARTS[part], e))
            if part == "app_ids":
                self.app._keep(app_ids=None)
            else:
                self._keep(**{part: None})

    def change(self, name, *args):
        """One of CHANGES; what it says when it's done."""
        p, team = self._signed_in()
        self.app.status("Asking Apple")
        part, said = getattr(self, name)(p, team, *args)
        if part:
            self._again(part, p, team)
        return said

    # -------------------------------------------------------------- App IDs

    def add_app_id(self, p, team, identifier, name):
        identifier = identifier.strip()
        if not re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", identifier):
            raise Refused("A bundle ID looks like com.example.app: letters, digits, dots and hyphens.")
        added = p.add_app_id(team.id, identifier, name.strip() or identifier)
        log("portal: new App ID %s" % added.identifier)
        return "app_ids", "Registered “%s”." % added.identifier

    def delete_app_id(self, p, team, app_id):
        a = self._listed("app_ids", "id", app_id)
        p.delete_app_id(team.id, app_id)
        log("portal: deleted the App ID %s" % a["identifier"])
        return "app_ids", "Deleted “%s”." % a["identifier"]

    def _app(self, app_id):
        a = self._listed("app_ids", "id", app_id)
        return portal.AppId(a["id"], a["identifier"], a["name"], {portal.APP_GROUPS: a["grouped"]}, a["expires"])

    def _assigned(self, app_id, groups):
        with self.app.lock:
            now = (self.app.i["portal"] or NONE)["assigned"]
            self._keep(assigned=dict(now, **{app_id: sorted(groups)}))

    def read_groups(self, p, team, app_id):
        """The app groups an App ID has now. Apple lists them nowhere but in
        its profile, which is made or renewed as it's asked for: only on a
        tap. They're known before others are set in their place."""
        entitlements = bundle.profile_plist(p.profile(team.id, self._app(app_id))).get("Entitlements")
        groups = entitlements.get("com.apple.security.application-groups") if isinstance(entitlements, dict) else None
        self._assigned(app_id, [g for g in groups if isinstance(g, str)] if isinstance(groups, list) else [])
        return None, ""

    def set_groups(self, p, team, app_id, identifiers):
        app = self._app(app_id)
        ids = [self._listed("groups", "identifier", g)["id"] for g in identifiers]
        p.set_groups(team.id, app, ids)
        self._assigned(app_id, identifiers)
        log("portal: %s has %s" % (app.identifier, ", ".join(identifiers) or "no app group"))
        return "app_ids", ("“%s” has %s now. An app gets them once it's signed and installed again (My apps › Refresh)."
                           % (app.name, "%d app group%s" % (len(ids), "" if len(ids) == 1 else "s") if ids
                              else "no app group"))

    # ------------------------------------------------------------- profiles

    def _file(self, name, data):
        return {"name": "%s.mobileprovision" % re.sub(r'[/\\:]', "-", name), "data": base64.b64encode(data).decode(),
                "type": "application/octet-stream"}

    def app_profile(self, app_id):
        """An App ID's own profile, as a file."""
        p, team = self._signed_in()
        app = self._app(app_id)
        return self._file(app.identifier, p.profile(team.id, app))

    def profile(self, profile_id):
        """One of the listed profiles, as a file."""
        p, team = self._signed_in()
        listed = self._listed("profiles", "id", profile_id)
        return self._file(listed["name"], p.profile_by_id(team.id, profile_id))

    def delete_profile(self, p, team, profile_id):
        listed = self._listed("profiles", "id", profile_id)
        p.delete_profile(team.id, profile_id)
        log("portal: deleted the profile %s" % listed["name"])
        return "profiles", "Deleted “%s”." % listed["name"]

    def delete_profiles(self, p, team):
        """Every profile; Apple's word on the first it refuses."""
        with self.app.lock:
            ids = [x["id"] for x in (self.app.i["portal"] or NONE)["profiles"] or [] if x["id"]]
        done, refused = 0, None
        for n, profile_id in enumerate(ids):
            self.app.progress("Deleting the profiles (%d of %d)" % (n + 1, len(ids)), n * 100 // len(ids))
            try:
                p.delete_profile(team.id, profile_id)
                done += 1
            except portal.Lost:
                raise
            except portal.PortalError as e:
                refused = refused or e
        log("portal: deleted %d of %d profiles" % (done, len(ids)))
        if refused and not done:
            raise refused
        return "profiles", "Deleted %d profile%s." % (done, "" if done == 1 else "s") + (
            " Apple kept %d: %s" % (len(ids) - done, refused) if refused else "")

    # ----------------------------------------------------------- app groups

    def add_group(self, p, team, identifier, name):
        identifier = identifier.strip()
        if not re.fullmatch(r"group(\.[A-Za-z0-9-]+)+", identifier):
            raise Refused("An app group's identifier starts with “group.”, like group.com.example.app.")
        p.add_group(team.id, identifier, name.strip() or identifier)
        return "groups", "Added “%s”." % identifier

    def rename_group(self, p, team, group_id, name):
        group = self._listed("groups", "id", group_id)
        if not name.strip():
            raise Refused("Type a name.")
        p.rename_group(team.id, group, name.strip())
        return "groups", "Renamed “%s”." % group["identifier"]

    def delete_group(self, p, team, group_id):
        group = self._listed("groups", "id", group_id)
        p.delete_group(team.id, group_id)
        log("portal: deleted the app group %s" % group["identifier"])
        return "groups", "Deleted “%s”." % group["identifier"]

    # -------------------------------------------------------------- devices

    def add_device(self, p, team, udid, name, kind):
        udid = udid.strip()
        if not UDID.fullmatch(udid):
            # Apple may keep a wrong one for a year.
            raise Refused("That isn't a UDID: 40 letters and digits, or 8, a hyphen and 16.")
        p.add_device(team.id, udid, name.strip() or "Device", kind == "tv")
        return "devices", "Registered “%s”." % (name.strip() or "Device")

    def rename_device(self, p, team, udid, name):
        device = self._listed("devices", "udid", udid)
        if not name.strip():
            raise Refused("Type a name.")
        p.rename_device(team.id, device, name.strip())
        return "devices", "Renamed to “%s”." % name.strip()

    def delete_device(self, p, team, udid):
        device = self._listed("devices", "udid", udid)
        p.delete_device(team.id, device)
        log("portal: removed a device")           # a device's name is often its owner's
        return "devices", "Removed “%s”." % device["name"]

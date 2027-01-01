"""siboot's page full screen: in a view of siboot's own over a-Shell, as
BariStore shows its store (its bridge.py; MIT, THIRD_PARTY_NOTICES.md).

a-Shell's browser keeps a bar of its own above the page ("a-Shell navigator")
and lays the page out itself: it jumps as the keyboard comes and keeps its old
size after a turn of the iPhone (ContentView.swift). siboot runs inside
a-Shell's process, so it can show the page itself: a web view in a plain view
controller, presented full screen over the window's root one and pinned to its
edges, the lower one to the top of the keyboard. UIKit then sizes and turns it
as in any app. These are public UIKit and WebKit calls, all on the main
thread, in one go (objc.py).

siboot's links (links.py) come through here too, on an iPhone: a-Shell would
run one's command once siboot quits, so while it runs, a-Shell's own handler
of links is replaced by one that knows siboot's (`catch_links`). It's put back
before anything else ends.

The view closes as siboot ends, whatever the reason, and the terminal comes
back; an update hands it to the next build (`hand_over`, launcher.py). When a
step fails nothing stays of it, and a-Shell's browser shows the page
(main.serve). Outside a-Shell there is no UIKit, and that's what happens."""

import ctypes
import queue
import threading
import time

from . import ashell, links
from .log import line as log
from .objc import ID, ObjC

BOOL, LONG, DOUBLE = ctypes.c_bool, ctypes.c_long, ctypes.c_double
FULL_SCREEN = 0                 # UIModalPresentationFullScreen
CROSS_DISSOLVE = 2              # UIModalTransitionStyleCrossDissolve
DARK = 2                        # UIUserInterfaceStyleDark: the status bar's text is light
IN_FRONT = 0                    # UISceneActivationStateForegroundActive
PAGE = (5 / 255, 11 / 255, 24 / 255, 1.0)       # the page's own colour (web.html's --page)
LOOKS, APART = 20, .15          # how often, and how many s apart, it's looked whether the window is free


class Closing(OSError):
    """What's over a-Shell's window is on its way out: the last siboot's view, when it's typed again at once."""


class Own:
    """The view as it's shown: its controller and web view (each retained),
    and the a-Shell window it's in."""

    def __init__(self, controller, web, window):
        self.controller, self.web, self.window = controller, web, window


class Bridge:
    """siboot's own view, once it's shown (`own`). Whoever takes it from here
    first closes it or hands it over, and only once; what's asked of it runs
    on the main thread, where it's looked at again, so nothing touches a view
    that closed meanwhile."""

    def __init__(self, objc=None, own=None):
        self.o, self.own = objc, own
        self.lock = threading.Lock()
        self.caught = None      # what gives a-Shell its links back, and where siboot's come in

    @classmethod
    def make(cls, handed=None):
        """`handed`: the view of the build before, after an update
        (`hand_over`)."""
        if ashell.is_ashell():
            try:
                objc = ObjC("UIKit", "WebKit")
                return cls(objc, Own(handed["controller"], handed["web"], handed["window"]) if handed else None)
            except (OSError, AttributeError) as e:
                log("page: no view of siboot's own (%s)" % e)
        if handed:
            handed["close"]()
        return cls()

    def _take(self):
        with self.lock:
            own, self.own = self.own, None
        return own

    def shown(self):
        return self.own is not None

    def present(self, url, window):
        """The page over a-Shell's window `window` (`ashell.context`), or the
        only one, or the one in front; whether it's shown."""
        if self.o is None or self.own is not None:
            return False
        if window == ashell.EXTENSION or window.startswith(ashell.LONG_COMMAND):
            return False
        for left in reversed(range(LOOKS)):
            try:
                self.own = self.o.main(lambda: self._present(url, window), undo=lambda own: self._dismiss(own, False))
                break
            except Exception as e:
                if not (left and isinstance(e, Closing)):
                    log("page: not full screen (%s)" % e)
                    return False
            time.sleep(APART)
        log("page: full screen")
        try:
            self.o.main(lambda: self._blank(url))
        except Exception as e:
            log("page: a-Shell's browser keeps it too (%s)" % e)
        return True

    def in_front(self):
        """Whether the view is what the user sees: its window's scene is in
        the front, and active."""
        def active(own):
            call = self.o.call
            window = call(ID, call(ID, own.controller, "view"), "window")
            scene = call(ID, window, "windowScene") if window else None
            return bool(scene) and call(LONG, scene, "activationState") == IN_FRONT
        return self._ask("couldn't tell what's in front", active) or False

    def load(self, url):
        self._ask("couldn't load", lambda own: self._load(own.web, url))

    def reload(self, url):
        """The page again, at the #route it was at when the view still knows
        it."""
        def again(own):
            if self._address(own.web).startswith(url):
                self.o.call(ID, own.web, "reload")
            else:
                self._load(own.web, url)
        self._ask("couldn't load again", again)

    def _ask(self, failing, work):
        """What `work(own)` answers on the main thread; None when there's no
        view, or no answer."""
        def turn():
            own = self.own
            return work(own) if own is not None else None
        try:
            return self.o.main(turn) if self.own is not None else None
        except Exception as e:
            log("page: %s (%s)" % (failing, e))
            return None

    # ------------------------------------------------------------ links

    def catch_links(self, take):
        """On an iPhone, siboot's links opened while it runs go to
        `take(words)` (`links.from_url`'s), on a thread of their own. Anything
        else a-Shell is opened with goes to its own handler, as it came. An
        iPad opens each link in a window of its own. Whether they're caught;
        when a step fails, a link waits until siboot quits."""
        if self.o is None or self.caught is not None:
            return False
        found = queue.Queue()
        try:
            back = self.o.main(lambda: self._catch(found), undo=lambda back: back and back())
        except Exception as e:
            log("page: links wait until siboot quits (%s)" % e)
            return False
        if back is None:
            return False
        self.caught = back, found

        def deliver():
            for words in iter(found.get, None):
                try:
                    log("page: a link came while siboot runs")
                    if words:       # `siboot` alone: it's in front already
                        take(words)
                except Exception as e:
                    log("page: the link couldn't be opened (%s)" % e)
        threading.Thread(target=deliver, daemon=True, name="links").start()
        return True

    def _catch(self, found):
        o, call = self.o, self.o.call
        if o.text(call(ID, call(ID, o.cls("UIDevice"), "currentDevice"), "model")).startswith("iPad"):
            return None
        delegate = next((d for _, d in self._windows() if d), None)
        if delegate is None:
            raise OSError("no window")

        def made(own):
            def opened(this, cmd, scene, contexts):
                """a-Shell's scene:openURLContexts:, on its main thread.
                Nothing is raised into it."""
                try:
                    came = [links.from_url(o.text(call(ID, call(ID, c, "URL"), "absoluteString")))
                            for c in o.items(contexts)]
                except Exception:
                    came = []
                if came and None not in came:
                    for words in came:
                        found.put(words)
                else:
                    own(this, cmd, scene, contexts)
            return opened
        return o.replace(delegate, "scene:openURLContexts:", (ID, ID), made)

    def _let_links_go(self):
        with self.lock:
            caught, self.caught = self.caught, None
        if caught is not None:
            caught[0]()     # no message is sent: any thread may
            caught[1].put(None)

    def stop(self):
        """Closes the view, the terminal back."""
        self._let_links_go()
        own = self._take()
        if own is not None:
            self._close(own)

    def hand_over(self):
        """The view for the next build of an update, as plain values, and
        `close`, for when there's none; forgotten here. None when siboot has
        no view of its own."""
        self._let_links_go()
        own = self._take()
        if own is None:
            return None
        return {"controller": own.controller, "web": own.web, "window": own.window, "close": lambda: self._close(own)}

    def _close(self, own):
        try:
            self.o.main(lambda: self._dismiss(own, True), must=True)
            log("page: closed, the terminal is back")
        except Exception as e:
            log("page: couldn't close (%s)" % e)

    # ------------------------------------------------------------ on the main thread

    def _windows(self):
        """a-Shell's windows: (the scene, its delegate)."""
        o = self.o
        app = o.call(ID, o.cls("UIApplication"), "sharedApplication")
        scenes = o.items(o.call(ID, app, "connectedScenes"))
        return [(scene, o.call(ID, scene, "delegate")) for scene in scenes]

    def _name(self, scene):
        """A window's identifier, as `ashell.context` gives it."""
        o = self.o
        return o.text(o.call(ID, o.call(ID, scene, "session"), "persistentIdentifier"))

    def _present(self, url, window):
        o, call = self.o, self.o.call
        windows = self._windows()
        found = [w for w in windows if self._name(w[0]) == window] or (windows if len(windows) == 1 else [
            w for w in windows if call(LONG, w[0], "activationState") == IN_FRONT])
        if not found:
            raise OSError("no window")
        scene, delegate = found[0]
        top = call(ID, delegate, "window") if o.responds(delegate, "window") else None
        root = call(ID, top, "rootViewController") if top else None
        if not root:
            raise OSError("no root view controller")
        over = call(ID, root, "presentedViewController")
        if over:
            raise (Closing if call(BOOL, over, "isBeingDismissed") else OSError)("a-Shell shows something over its window")
        web = controller = None
        try:
            web, controller = o.new("WKWebView"), o.new("UIViewController")
            view = call(ID, controller, "view") if web and controller else None
            guide = call(ID, view, "keyboardLayoutGuide") if o.responds(view, "keyboardLayoutGuide") else None
            if not guide:
                raise OSError("no view")            # UIKit throws at a nil it's given, and a-Shell would end
            call(BOOL, top, "endEditing:", (BOOL, True))                # the terminal's keyboard
            colour = call(ID, o.cls("UIColor"), "colorWithRed:green:blue:alpha:", *((DOUBLE, c) for c in PAGE))
            call(None, view, "setBackgroundColor:", (ID, colour))       # until the page is drawn, and under it
            call(None, web, "setOpaque:", (BOOL, False))
            call(None, web, "setBackgroundColor:", (ID, call(ID, o.cls("UIColor"), "clearColor")))
            call(None, web, "setAllowsBackForwardNavigationGestures:", (BOOL, True))    # as in a-Shell's browser
            call(None, web, "setTranslatesAutoresizingMaskIntoConstraints:", (BOOL, False))
            call(None, view, "addSubview:", (ID, web))
            if o.responds(guide, "setUsesBottomSafeArea:"):             # iOS 17: down to the screen's edge
                call(None, guide, "setUsesBottomSafeArea:", (BOOL, False))
            for edge, to, its in (("topAnchor", view, "topAnchor"), ("leadingAnchor", view, "leadingAnchor"),
                                  ("trailingAnchor", view, "trailingAnchor"), ("bottomAnchor", guide, "topAnchor")):
                pin = call(ID, call(ID, web, edge), "constraintEqualToAnchor:", (ID, call(ID, to, its)))
                call(None, pin, "setActive:", (BOOL, True))
            call(None, controller, "setModalPresentationStyle:", (LONG, FULL_SCREEN))
            call(None, controller, "setModalTransitionStyle:", (LONG, CROSS_DISSOLVE))
            call(None, controller, "setOverrideUserInterfaceStyle:", (LONG, DARK))
            self._load(web, url)
            own = Own(controller, web, self._name(scene))
            call(None, root, "presentViewController:animated:completion:", (ID, controller), (BOOL, True), (ID, None))
            return own
        except BaseException:
            for made in (web, controller):
                if made:
                    call(None, made, "release")
            raise

    def _dismiss(self, own, terminal):
        """`terminal`: a-Shell's own "hideWebView" first, which gives its
        terminal the keyboard and forgets its browser was used
        (ContentView.swift)."""
        o, call = self.o, self.o.call
        if terminal:
            center = call(ID, o.cls("NSNotificationCenter"), "defaultCenter")
            call(None, center, "postNotificationName:object:", (ID, o.string("hideWebView")), (ID, None))
        call(None, own.controller, "dismissViewControllerAnimated:completion:", (BOOL, True), (ID, None))
        call(None, own.web, "release")
        call(None, own.controller, "release")

    def _load(self, web, url):
        o = self.o
        address = o.call(ID, o.cls("NSURL"), "URLWithString:", (ID, o.string(url)))
        if not address:
            raise OSError("not an address")
        request = o.call(ID, o.cls("NSURLRequest"), "requestWithURL:", (ID, address))
        o.call(ID, web, "loadRequest:", (ID, request))

    def _address(self, web):
        url = self.o.call(ID, web, "URL")
        return self.o.text(self.o.call(ID, url, "absoluteString")) if url else ""

    def _blank(self, url):
        """a-Shell's browsers that show the page too (an earlier siboot's, or
        one a-Shell restored) let go of it: it would go on asking, unseen."""
        o = self.o
        for _, delegate in self._windows():
            web = o.ivar(delegate, "webView") if delegate else None
            if web and o.call(BOOL, web, "isKindOfClass:", (ID, o.cls("WKWebView"))) and \
                    self._address(web).startswith(url):
                o.call(ID, web, "loadHTMLString:baseURL:", (ID, o.string("")), (ID, None))

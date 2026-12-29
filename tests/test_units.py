import asyncio
import json

import numpy as np
import pytest
from PIL import Image

from skyhook import apps, config, keymap, mcp, niri, safety, tools, voice, wl


def test_chords():
    assert keymap.normalise("Ctrl+Shift+T") == (("ctrl", "shift"), "t")
    assert keymap.normalise("Return") == ((), "enter")
    assert keymap.normalise("ctrl++") == (("ctrl",), "plus")
    assert keymap.parse_chord("ctrl+c") == (["ctrl"], 46)
    assert keymap.parse_chord("?") == (["shift"], 53)
    for bad in ("", "hyper+a", "ctrl+nope", "+"):
        if bad != "+":
            with pytest.raises(ValueError):
                keymap.normalise(bad)


def test_us_keys_match_evdev_codes():
    assert [keymap.CHARS[c][0] for c in "1q a\\z/"] == [2, 16, 57, 30, 43, 44, 53]
    assert keymap.CHARS["A"] == (30, True)


def test_extra_characters_split_in_twelves():
    text = "abcdefghijklmnop" + "".join(chr(0x430 + i) for i in range(30))
    parts = list(keymap.chunks(text))
    assert "".join(p for p, _ in parts) == text
    assert all(len(e) <= 12 for _, e in parts)
    assert "\x1b" not in keymap.clean("a\x1bb\r\n")


@pytest.mark.parametrize("label", ["Send", "Delete forever", "Pay now", "Sign in", "Don't save", "Empty Trash"])
def test_risky_labels(label):
    assert safety.click_reason(label)


@pytest.mark.parametrize(
    "label", ["Search field", "New tab", "Reply box", "Format menu", "Facebook logo", "Sender name"]
)
def test_plain_labels(label):
    assert safety.click_reason(label) is None


def test_terminal_and_chat_enter():
    assert "rm -rf x" in safety.key_reason("enter", "Alacritty", "", "rm -rf x")
    assert safety.key_reason("ctrl+j", "Alacritty", "")
    assert safety.type_reason("ls\n", "Alacritty", "")
    assert safety.type_reason("ls", "Alacritty", "") is None
    assert safety.key_reason("enter", "firefox", "Inbox - Gmail")
    assert safety.key_reason("enter", "firefox", "Wikipedia") is None
    assert safety.key_reason("ctrl+q", "firefox", "Wikipedia")
    assert safety.key_reason("alt+f4", "x", "y")
    assert safety.vault("org.keepassxc.KeePassXC")


def test_apps(tmp_path):
    entry = "[Desktop Entry]\nType=Application\nName={}\nGenericName={}\nExec=x %U\n"
    (tmp_path / "firefox.desktop").write_text(entry.format("Firefox", "Web Browser"))
    (tmp_path / "org.gnome.Nautilus.desktop").write_text(entry.format("Files", "File Manager"))
    (tmp_path / "hidden.desktop").write_text(entry.format("Hidden", "") + "NoDisplay=true\n")
    found = apps.installed([tmp_path])
    assert {a.name for a in found} == {"Firefox", "Files"}
    assert apps.find("file manager", found).name == "Files"
    assert apps.find("nautilus", found).name == "Files"
    assert apps.find("fierfox", found).name == "Firefox"
    assert apps.find("photoshop", found) is None


def test_every_screen_orientation_round_trips():
    # A dot captured in the framebuffer must come out upright where the pointer maths would aim for it.
    for t in range(8):
        for x, y in ((0.1, 0.2), (0.7, 0.9)):
            u, v = wl.to_framebuffer(x, y, t)
            fb = Image.new("L", (100, 100))
            fb.putpixel((int(u * 100), int(v * 100)), 255)
            for op in wl.UPRIGHT.get(t, ()):
                fb = fb.transpose(op)
            left, top, *_ = fb.getbbox()
            assert abs(left - x * 100) <= 1 and abs(top - y * 100) <= 1, t


def test_urls():
    assert apps.web_url("example.com") == "https://example.com"
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://", "a b"):
        with pytest.raises(ValueError):
            apps.web_url(bad)


def test_endpoint_stops_after_silence():
    rng = np.random.default_rng(1)
    quiet = (rng.normal(0, 30, 800)).astype(np.int16).tobytes()
    loud = (rng.normal(0, 4000, 800)).astype(np.int16).tobytes()
    e = voice.Endpoint(1.0)
    assert not any(e.feed(c) for c in [quiet] * 10 + [loud] * 20 + [quiet] * 15)
    assert any(e.feed(quiet) for _ in range(10))
    assert e.heard
    e = voice.Endpoint(1.0, give_up=2)
    assert any(e.feed(quiet) for _ in range(41))
    assert not e.heard


class FakeHost:
    def __init__(self, mode="act", yes=True):
        self.mode, self.yes, self.on = mode, yes, True
        self.asked, self.marks = [], []

    def running(self):
        return self.on

    def confirm(self, s):
        self.asked.append(s)
        return self.yes

    def ask(self, q):
        return "blue"

    def step(self, t):
        pass

    def clear_view(self, clear):
        pass

    def mark(self, *a):
        self.marks.append(a)


class FakeWl:
    def __init__(self):
        self.did = []

    def screenshot(self, output=None, cursor=True):
        return Image.new("RGB", (1920, 1080))

    def __getattr__(self, name):
        def record(*a):
            if name not in ("release_all", "close"):
                self.did.append((name, *a))

        return record


@pytest.fixture
def desk(monkeypatch):
    win = {"id": 1, "app_id": "firefox", "title": "Page", "is_focused": True, "workspace_id": 1}
    monkeypatch.setattr(niri, "focused_window", lambda: win)
    monkeypatch.setattr(niri, "focused_output", lambda: {"name": "A"})
    monkeypatch.setattr(niri, "windows", lambda: [win])
    monkeypatch.setattr(niri, "workspaces", lambda: [{"id": 1, "is_active": True}])
    wl, host = FakeWl(), FakeHost()
    d = tools.Desktop(host, connect=lambda: wl)
    d.look()
    return d, host, wl, win


def act(d, *steps):
    out = d.call("act", {"steps": list(steps)})
    return next(c["text"] for c in out if c["type"] == "text")


def test_click_maps_screenshot_pixels(desk):
    d, host, wl, _ = desk
    assert d.shot.size == (1440, 810)
    act(d, {"do": "click", "x": 720, "y": 405, "target": "Search"})
    move = next(c for c in wl.did if c[0] == "move")
    assert move[1] == pytest.approx(0.5, abs=0.001) and move[2] == pytest.approx(0.5, abs=0.001)
    assert not host.asked


def test_refused_step_stops_the_rest(desk):
    d, host, wl, _ = desk
    host.yes = False
    text = act(
        d, {"do": "type", "text": "hi"}, {"do": "click", "x": 5, "y": 5, "target": "Send"}, {"do": "key", "keys": "a"}
    )
    assert "Step 2 was not done" in text and host.asked == ["Click “Send”"]
    assert [c[0] for c in wl.did] == ["type_text"]


def test_terminal_command_is_shown_before_enter(desk):
    d, host, _, win = desk
    win["app_id"] = "Alacritty"
    act(d, {"do": "type", "text": "sudo reboot"}, {"do": "key", "keys": "enter"})
    assert host.asked == ["Run in the terminal: sudo reboot"]


def test_edited_terminal_lines_and_long_commands_are_shown_honestly(desk):
    from skyhook.daemon import shorten

    d, host, _, win = desk
    win["app_id"] = "Alacritty"
    act(d, {"do": "key", "keys": "up"}, {"do": "type", "text": " && x"}, {"do": "key", "keys": "enter"})
    assert "[up]" in host.asked[0] and "&& x" in host.asked[0]
    long = shorten("echo " + "a" * 3000 + "; rm -rf ~")
    assert long.endswith("rm -rf ~") and "characters not shown" in long and len(long) < 1000


def test_focus_change_stops_the_batch(desk, monkeypatch):
    d, _, wl, win = desk
    monkeypatch.setattr(niri, "focused_window", lambda: {**win, "id": 2})
    assert "another window took the focus" in act(d, {"do": "type", "text": "secret"})
    assert not wl.did


def test_password_manager_is_off_limits(desk):
    d, _, wl, win = desk
    win["app_id"] = "org.keepassxc.KeePassXC"
    for call in (
        ("look", {}),
        ("act", {"steps": [{"do": "type", "text": "x"}]}),
        ("zoom", dict(x=0, y=0, width=9, height=9)),
    ):
        with pytest.raises(tools.Refused):
            d.call(*call)
    assert not wl.did


def test_show_mode_does_nothing(desk, monkeypatch):
    d, host, wl, _ = desk
    host.mode = "show"
    monkeypatch.setattr(d, "_pause", lambda s: None)
    monkeypatch.setattr(apps, "launch", lambda a: pytest.fail("launched"))
    monkeypatch.setattr(apps, "installed", lambda: [apps.App("firefox", "Firefox", ())])
    assert "Show mode" in act(d, {"do": "click", "x": 5, "y": 5, "target": "Send"})
    assert "Show mode" in d.call("open_app", {"name": "firefox"})[0]["text"]
    assert host.marks and not wl.did


def test_ask_mode_approves_everything(desk):
    d, host, wl, _ = desk
    host.mode, host.yes = "ask", False
    with pytest.raises(tools.Refused):
        act(d, {"do": "scroll", "amount": 3})
    assert host.asked and not wl.did


def test_stopped_task_cannot_act(desk):
    d, host, wl, _ = desk
    host.on = False
    with pytest.raises(tools.Stopped):
        act(d, {"do": "key", "keys": "a"})
    assert not wl.did


@pytest.mark.parametrize("step", [
    {"do": "click", "x": 5000, "y": 1, "target": "x"}, {"do": "click", "x": 1, "y": 1}, {"do": "key", "keys": "zz"},
    {"do": "type"}, {"do": "explode"}, {"do": "click", "target": "x"},
])  # fmt: skip
def test_bad_steps_do_nothing(desk, step):
    d, _, wl, _ = desk
    with pytest.raises(tools.Refused):
        act(d, {"do": "key", "keys": "a"}, step)
    assert not wl.did


def test_mcp():
    init = mcp.handle({"id": 1, "method": "initialize", "params": {"protocolVersion": "x"}}, None)
    assert init["result"]["protocolVersion"] == "x"
    assert mcp.handle({"method": "notifications/initialized"}, None) is None

    def no(name, args):
        raise tools.Refused("nope")

    r = mcp.handle({"id": 2, "method": "tools/call", "params": {"name": "look"}}, no)["result"]
    assert r["isError"] and r["content"][0]["text"] == "nope"
    json.dumps(mcp.handle({"id": 3, "method": "tools/list"}, None))


def test_config_and_history(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "d"))
    c = config.Config.load()
    assert c.mode == "act"
    c.mode = "ask"
    c.save()
    assert config.Config.load().mode == "ask"
    assert config.config_file().stat().st_mode & 0o777 == 0o600
    config.add_history({"request": "a"})
    config.add_history({"request": "b"})
    assert [h["request"] for h in config.history()] == ["b", "a"]


def test_confirm_needs_the_current_question(tmp_path, monkeypatch):
    from skyhook.daemon import Daemon

    class Ui:
        transport = type("T", (), {"get_write_buffer_size": lambda s: 0})()

        def is_closing(self):
            return False

        def write(self, raw):
            pass

    async def go():
        d = Daemon(config.Config(), overlay=False)
        d.loop = asyncio.get_running_loop()
        d.active = True
        assert await asyncio.to_thread(d.confirm, "x") is False  # no overlay: no
        d.uis.add(Ui())
        t = asyncio.create_task(asyncio.to_thread(d.confirm, "x"))
        while not d.pending:
            await asyncio.sleep(0.01)
        await d.on_ui({"do": "answer", "id": d.pending_id - 1, "yes": True}, None)
        await d.on_ui({"do": "submit", "text": "yes"}, None)
        assert not t.done() and d.task is not None
        d.task.cancel()
        await d.on_ui({"do": "answer", "id": d.pending_id, "yes": True}, None)
        assert await t is True

    asyncio.run(go())

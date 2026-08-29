from bolt.types import Capability
from bolt.understanding import parse_intent


def test_volume_mute():
    i = parse_intent("volume mute")
    assert i.capability == Capability.ADJUST_VOLUME
    assert i.params["action"] == "mute"


def test_open_notepad():
    i = parse_intent("open notepad")
    assert i.capability == Capability.LAUNCH_APPLICATION
    assert i.params["name"] == "notepad"


def test_list_windows():
    i = parse_intent("list windows")
    assert i.capability == Capability.LIST_WINDOWS


def test_search_web():
    i = parse_intent("search python docs")
    assert i.capability == Capability.SEARCH_WEB
    assert "python" in i.params["query"]


def test_unknown():
    i = parse_intent("xyzzy unexplained")
    assert i.capability is None
    assert i.confidence == 0.0


def test_help():
    i = parse_intent("help")
    assert i.capability == Capability.LIST_ITEMS

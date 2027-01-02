"""Every stored image is announced, even after an outage (DEF-095)."""
import json
import urllib.error

import pytest

from test_plugin_token import BASE_ENV, _load_plugin

ENV = {"AI_CONTROLLER_URL": BASE_ENV["AI_CONTROLLER_URL"], "FHIR_BRIDGE_URL": "http://integration-hub:8012"}


class Site:
    """The database of Orthanc, which outlives the plugin, and the two targets."""

    def __init__(self, monkeypatch):
        self.monkeypatch, self.log, self.places, self.deleted = monkeypatch, [], {}, set()
        self.told, self.answers = {"ai-controller": [], "integration-hub": []}, []

    def store(self, *images: str) -> None:
        for image in images:
            for change, what in (("NewInstance", image), ("NewSeries", f"series-{image}")):
                self.log.append({"Seq": len(self.log) + 1, "ChangeType": change, "ID": what})

    def _get(self, uri: str) -> str:
        if uri == "/changes?last":
            return json.dumps({"Changes": self.log[-1:], "Done": True, "Last": len(self.log)})
        if uri.startswith("/instances/"):
            if uri.removeprefix("/instances/") in self.deleted:
                raise self.stub.OrthancException(17, "Unknown resource")
            return "{}"
        since = int(uri.split("since=")[1].split("&")[0])
        page = self.log[since:since + 3]
        return json.dumps({"Changes": page, "Done": since + 3 >= len(self.log), "Last": 0})

    def start(self) -> None:
        """Start Orthanc, let it announce what it has to, and stop it."""
        mod, stub = _load_plugin(self.monkeypatch, ENV)
        stub.RestApiGet = self._get
        stub.GetKeyValue = lambda store, key: self.places.get((store, key))
        stub.StoreKeyValue = lambda store, key, value: self.places.__setitem__((store, key), value)
        self.stub, self.errors = stub, stub.errors

        def post(url: str, body: dict) -> None:
            answer = self.answers.pop(0) if self.answers else None
            if answer == "power cut":
                mod._stopping.set()
                raise urllib.error.URLError("no network")
            if answer:
                raise answer
            self.told[url.split("//")[1].split(":")[0]].extend(body.values())
        self.monkeypatch.setattr(mod, "_post_json", post)
        self.monkeypatch.setattr(mod._stopping, "wait", lambda _: None)
        self.monkeypatch.setattr(mod._news, "wait", lambda _: mod._stopping.set())
        for name in mod.TARGETS:
            mod._stopping.clear()
            mod._follow(name)


@pytest.fixture
def site(monkeypatch) -> Site:
    site = Site(monkeypatch)
    site.store("before")
    site.start()
    return site


def both(*images: str) -> dict:
    return {"ai-controller": list(images), "integration-hub": list(images)}


def test_the_images_of_before_the_first_start_are_not_announced(site):
    assert site.told == both()


def test_each_image_is_announced_once(site):
    site.store("a", "b", "c")
    site.start()
    site.start()
    assert site.told == both("a", "b", "c")


def test_an_image_waits_for_a_target_that_is_down(site):
    site.answers = [urllib.error.URLError("down"), urllib.error.HTTPError("", 401, "", None, None)] * 40
    site.store("a", "b")
    site.start()
    assert site.told == both("a", "b")


def test_an_image_of_before_a_power_cut_is_announced_after_it(site):
    site.answers = [None, "power cut", "power cut"]
    site.store("a", "b")
    site.start()
    assert site.told == {"ai-controller": ["a"], "integration-hub": []}
    site.start()
    assert site.told == both("a", "b")


def test_an_image_that_a_target_refuses_does_not_hold_the_next_ones(site):
    site.answers = [urllib.error.HTTPError("", 503, "refused", None, None)] * 30
    site.store("a", "b")
    site.start()
    assert site.told == {"ai-controller": ["b"], "integration-hub": ["a", "b"]}
    assert "not announced" in site.errors[0]


def test_an_image_deleted_since_does_not_hold_the_next_ones(site):
    """DEF-137: five minutes for each image of a study that was sent by mistake, then deleted."""
    refusal = urllib.error.HTTPError("", 503, "Orthanc unreachable: 404", None, None)
    site.answers = [refusal, refusal, None]
    site.store("a", "b", "c")
    site.deleted = {"a", "b"}
    site.start()
    assert site.told == {"ai-controller": ["c"], "integration-hub": ["a", "b", "c"]}
    assert not site.errors

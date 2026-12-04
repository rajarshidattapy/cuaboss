from cuaboss.perception import (Element, OmniParserProvider, Perceiver, Provider, group_words, iou, score)


def test_semantic_find_prefers_exact_and_role(desk):
    p = desk.perceiver
    assert p.find("New note button")[0].name == "New note"
    assert p.find("settings")[0].name == "Settings"
    assert p.find("something that is not there") == []
    assert p.find("Save", role="button") == []  # wrong screen
    assert "[1] button" in p.describe()


def test_score_prefers_accessibility_over_pixels():
    a = Element("Save", "button", 0, 0, 10, 10, "a11y")
    o = Element("Save", "text", 0, 0, 10, 10, "ocr")
    assert score("Save", a) > score("Save", o)
    assert score("Save", Element("Save", "button", 0, 0, 1, 1, enabled=False)) < score("Save", a)


def test_merge_dedups_overlapping_sources_keeps_a11y():
    class P1(Provider):
        def elements(self, d):
            return [Element("Save", "button", 10, 10, 50, 20, "a11y")]

    class P2(Provider):
        source = "ocr"

        def elements(self, d):
            return [Element("Save", "text", 12, 11, 48, 18, "ocr"), Element("Cancel", "text", 100, 10, 50, 20, "ocr")]

    class D:
        def frame_signature(self): return b"x"
        @staticmethod
        def frame_diff(a, b): return 0

    p = Perceiver(D(), [P1(), P2()], ttl=0)
    els = p.refresh(force=True)
    assert [e.name for e in els] == ["Save", "Cancel"] and els[0].source == "a11y"
    assert iou(els[0], els[1]) == 0


def test_broken_provider_is_isolated(desk):
    class Bad(Provider):
        def elements(self, d):
            raise RuntimeError("boom")

    p = Perceiver(desk, [Bad()] + desk.perceiver.providers, ttl=0)
    assert p.find("New note")
    assert "boom" in p.errors[0]


def test_ocr_words_group_into_lines():
    words = [(1, 1, 1, "Save", 10, 10, 30, 12, 90.0), (1, 1, 1, "As", 45, 10, 15, 12, 90.0),
             (1, 1, 1, "Cancel", 300, 10, 40, 12, 80.0)]
    els = group_words(words)
    assert sorted(e.name for e in els) == ["Cancel", "Save As"]


def test_omniparser_callable_maps_normalised_boxes(desk):
    def parse(img):
        return [{"content": "gear icon", "type": "icon", "bbox": [0.5, 0.5, 0.6, 0.6]}]

    prov = OmniParserProvider(parse=parse)
    els = prov.elements(desk)
    assert els[0].source == "vision" and (els[0].x, els[0].y) == (160, 100)
    p = Perceiver(desk, [prov], ttl=0)
    assert p.find("gear")[0].name == "gear icon"


def test_element_at_and_cache(desk):
    p = desk.perceiver
    p.refresh(force=True)
    assert p.element_at(70, 35).name == "New note"
    assert p.element_at(0, 199) is None

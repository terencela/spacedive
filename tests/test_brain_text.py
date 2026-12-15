from spacedive.brain.brain import text_candidates


def test_german_search_and_type_payloads():
    assert "Wetter Zürich" in text_candidates("öffne Safari und such Wetter Zürich").values()
    assert "Zügen nach Bern" in text_candidates("google nach Zügen nach Bern").values()
    assert "Hallo Anna" in text_candidates("schreib Hallo Anna in das Textfeld").values()

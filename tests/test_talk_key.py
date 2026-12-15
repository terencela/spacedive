from spacedive.voice.hotkey import ANSI_GRAVE, ISO_SECTION, talk_keycodes


def test_iso_listens_only_to_section_key():
    # Swiss ISO: 50 is the < key next to left Shift and must keep typing.
    assert talk_keycodes("ISO") == {ISO_SECTION}


def test_ansi_and_jis_listen_to_grave():
    assert talk_keycodes("ANSI") == {ANSI_GRAVE}
    assert talk_keycodes("JIS") == {ANSI_GRAVE}


def test_unknown_layout_keeps_both():
    assert talk_keycodes("") == {ISO_SECTION, ANSI_GRAVE}

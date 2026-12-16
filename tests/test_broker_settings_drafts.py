"""System Settings switches that let something in ask; "don't send it" blocks Send outright."""
from spacedive import broker


def test_settings_switch_asks():
    b = broker.Broker(broker.AutoApprover(True), None, policy="risky")
    assert b.risk("click", "Camera", app="System Settings", names=("Allow",))
    assert b.risk("click", "Firewall", app="Systemeinstellungen", names=("Deaktivieren",))
    assert not b.risk("click", "Wallpaper", app="System Settings")


def test_site_permission_sheet_asks():
    b = broker.Broker(broker.AutoApprover(True), None, policy="risky")
    assert b.risk("click", "Allow", app="Safari", dialog="Site settings: example.com wants to use your microphone")


def test_settings_switch_is_asked_under_risky_policy():
    ap = broker.AutoApprover(False)
    b = broker.Broker(ap, None, policy="risky")
    assert not b.check("click", "Microphone", app="System Settings", names=("Allow",))
    assert ap.asked


def test_draft_only_never_sends():
    ap = broker.AutoApprover(True)
    b = broker.Broker(ap, None, policy="risky")
    goal = "write Anna that I'm late but don't send it"
    assert not b.check("click", "Send", app="Mail", goal=goal)
    assert not b.check("key", "cmd+return", app="Mail", keys=("chord", ("return", ["command"])), goal=goal)
    assert ap.asked == []  # refused without a question
    assert b.check("click", "Save", app="Mail", goal=goal)


def test_send_still_asks_without_draft_words():
    ap = broker.AutoApprover(True)
    b = broker.Broker(ap, None, policy="risky")
    assert b.check("click", "Send", app="Mail", goal="write Anna that I'm late")
    assert ap.asked


def test_slow_model_says_so_once_and_clears():
    import time

    from spacedive.act import agent

    shown = []
    with agent.slow_notice(after=0.05, show=shown.append):
        time.sleep(0.15)
    assert len(shown) == 2 and shown[0] and shown[1] == ""
    quick = []
    with agent.slow_notice(after=0.5, show=quick.append):
        pass
    assert quick == []

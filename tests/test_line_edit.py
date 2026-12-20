"""Typing a changed line writes over that line only."""
# ------------------------------------------------------------------ typing: one line edited in place, decided from the text


DOC = ("Spring offsite 2027\nThe kickoff meeting starts on Wednesday at 10 am in room Pilatus.\n"
       "Dress code: business casual.\nBudget for team activities: CHF 3000 per team.\nPlease confirm by 28 February with Anna.")


def test_an_edited_line_is_written_over_in_place():
    from spacedive.act import typing as t

    for goal, new, old in (
        ("Change the line about the meeting time to 3 pm",
         "The kickoff meeting starts on Wednesday at 3 pm in room Pilatus.",
         "The kickoff meeting starts on Wednesday at 10 am in room Pilatus."),
        ("Change only this one line to: Dress code: smart casual.", "Dress code: smart casual.", "Dress code: business casual."),
        ("it's CHF 4,500 now", "Budget for team activities: CHF 4,500 per team.", "Budget for team activities: CHF 3000 per team."),
    ):
        p = t.plan(goal, "AXTextArea", DOC, new)
        assert p.mode == "insert" and p.span == (DOC.index(old), len(old))
        assert p.expect == DOC.replace(old, new)
        assert p.expect.count("\n") == DOC.count("\n")


def test_new_text_still_goes_at_the_end():
    from spacedive.act import typing as t

    p = t.plan("Add a last line to the document: Questions? Ask Anna.", "AXTextArea", DOC, "Questions? Ask Anna.")
    assert p.mode == "insert" and p.span is None and p.expect == DOC + "\nQuestions? Ask Anna."
    # a look-alike list item is new, not an edit of its neighbour
    assert t.plan("add eggs", "AXTextArea", "Todo\n- buy milk\n- buy bread", "- buy eggs").span is None
    # a fragment never wipes a document of several lines
    assert t.plan("Change it to 3 pm", "AXTextArea", DOC, "3 pm").expect.startswith(DOC)


def test_a_full_rewrite_replaces_the_whole_value():
    from spacedive.act import typing as t

    rewrite = DOC.replace("recieve", "receive").replace("10 am", "11 am")
    assert t.plan("clean this up", "AXTextArea", DOC, rewrite + "\n").mode == "replace"


def test_the_span_is_selected_before_writing():
    from spacedive.act import typing as t

    sel = []
    f = t.Field(get=lambda a: DOC, settable=lambda a: True, set=lambda a, v: True, selected=lambda: 0,
                select=lambda s, n: sel.append((s, n)) or True)
    p = t.plan("x", "AXTextArea", DOC, "Dress code: smart casual.")
    t._aim(f, p, DOC)
    assert sel == [p.span]

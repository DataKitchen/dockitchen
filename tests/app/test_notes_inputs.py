from dockitchen.app.notes_inputs import title_and_notes_keys


def test_brief_is_the_notes():
    t = {"inputs": [{"key": "title", "label": "T"}, {"key": "links", "label": "L", "type": "text"},
                    {"key": "brief", "label": "B", "type": "text"}]}
    assert title_and_notes_keys(t) == ("title", "brief")


def test_first_text_input_without_brief():
    t = {"inputs": [{"key": "question", "label": "Q"}, {"key": "slug", "label": "S"},
                    {"key": "notes", "label": "N", "type": "text"}]}
    assert title_and_notes_keys(t) == ("question", "notes")


def test_no_notes_input():
    assert title_and_notes_keys({"inputs": [{"key": "title", "label": "T"}]}) == ("title", None)
    assert title_and_notes_keys({}) == (None, None)

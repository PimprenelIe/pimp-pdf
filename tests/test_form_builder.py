import pymupdf

from pimppdf import form_builder as fb
from pimppdf.annotations import SetFieldValue
from pimppdf.document import PdfDocument


def blank() -> PdfDocument:
    doc = pymupdf.open()
    doc.new_page()
    return PdfDocument.from_bytes(doc.tobytes())


_pages = []  # widgets only hold a weak reference to their page


def widgets(document, name=None):
    page = document.doc[0]
    _pages.append(page)
    return [w for w in page.widgets() if name is None or w.field_name == name]


def add(document, kind, name, rect=(50, 50, 200, 90), **kw):
    command = fb.AddField(0, fb.make_spec(kind, name, rect, **kw))
    command.do(document)
    return command


def test_add_each_kind_and_reload():
    document = blank()
    for i, kind in enumerate(fb.KINDS):
        add(document, kind, kind, (50, 20 + 60 * i, 200, 60 + 60 * i), label=f"L {kind}",
            required=kind == fb.TEXT, options=["a", "b"] if kind in fb.WITH_OPTIONS else [])
    reloaded = pymupdf.open(stream=document.doc.tobytes())
    page = reloaded[0]
    found = {w.field_name: w for w in page.widgets()}
    assert set(found) == set(fb.KINDS)
    for kind, widget in found.items():
        assert fb.kind_of(widget) == kind
    assert found[fb.COMBOBOX].choice_values == ["a", "b"]
    assert fb.spec_of(page, found[fb.TEXT])["required"]
    assert fb.spec_of(page, found[fb.TEXT])["label"] == "L text"
    radio = fb.spec_of(page, found[fb.RADIO])
    assert (radio["label"], radio["options"]) == ("L radio", ["a", "b"])


def test_add_undo_redo():
    document = blank()
    command = add(document, fb.TEXT, "nom")
    assert widgets(document, "nom")
    command.undo(document)
    assert not widgets(document)
    command.do(document)
    assert widgets(document, "nom")


def test_delete_undo_restores_the_field():
    document = blank()
    command = add(document, fb.COMBOBOX, "pays", readonly=True, options=["FR", "DE"])
    delete = fb.DeleteField(0, command.xref)
    delete.do(document)
    assert not widgets(document)
    delete.undo(document)
    restored = widgets(document, "pays")[0]
    assert fb.spec_of(document.doc[0], restored)["readonly"]
    assert restored.choice_values == ["FR", "DE"]


def test_radio_group_is_exclusive_and_moves_as_one():
    document = blank()
    command = add(document, fb.RADIO, "choix", (50, 50, 64, 114), options=["Oui", "Non", "Peut-être"])
    buttons = widgets(document, "choix")
    assert len(buttons) == 3
    assert len({w.on_state() for w in buttons}) == 3  # distinct export values
    fb.MoveField(0, command.xref, 30, 10).do(document)
    assert [tuple(w.rect)[:2] for w in widgets(document, "choix")] == [(80, 60), (80, 80), (80, 100)]
    document.history.push(SetFieldValue(0, widgets(document, "choix")[1].xref, True))
    document.history.push(SetFieldValue(0, widgets(document, "choix")[2].xref, True))
    page = document.doc[0]
    assert [w.field_value for w in page.widgets() if w.field_name == "choix"].count("Off") == 2
    delete = fb.DeleteField(0, command.xref)
    delete.do(document)
    assert not widgets(document)
    delete.undo(document)
    assert len(widgets(document, "choix")) == 3


def test_move_undo():
    document = blank()
    command = add(document, fb.TEXT, "a", (50, 50, 150, 70))
    move = fb.MoveField(0, command.xref, 5, -3)
    move.do(document)
    assert tuple(widgets(document, "a")[0].rect) == (55, 47, 155, 67)
    move.undo(document)
    assert tuple(widgets(document, "a")[0].rect) == (50, 50, 150, 70)


def test_edit_changes_type_label_and_options_and_undoes():
    document = blank()
    command = add(document, fb.TEXT, "a", label="Avant")
    edit = fb.EditField(0, command.xref, fb.make_spec(fb.LISTBOX, "b", (50, 50, 200, 90),
                                                      label="Après", options=["x", "y"]))
    edit.do(document)
    assert not widgets(document, "a")
    assert widgets(document, "b")[0].choice_values == ["x", "y"]
    edit.undo(document)
    assert [w.field_label for w in widgets(document, "a")] == ["Avant"]
    assert not widgets(document, "b")


def test_names():
    document = blank()
    add(document, fb.TEXT, "date_de_naissance")
    assert fb.unique_name(document.doc, "Date de naissance") == "date_de_naissance_2"
    assert fb.unique_name(document.doc, "Prénom éèà") == "prenom_eea"
    assert fb.unique_name(document.doc, "!!!") == "champ"
    own = {widgets(document)[0].xref}
    assert fb.unique_name(document.doc, "date_de_naissance", skip=own) == "date_de_naissance"
    assert fb.default_name(document.doc, fb.CHECKBOX) == "case_a_cocher"


def test_geometry():
    page = pymupdf.Rect(0, 0, 200, 200)
    click = fb.normalize_rect(fb.TEXT, pymupdf.Rect(10, 10, 10, 10), page)
    assert (click.width, click.height) == (160, 20)
    box = fb.normalize_rect(fb.CHECKBOX, pymupdf.Rect(10, 10, 40, 20), page)
    assert box.width == box.height == 30
    inside = fb.normalize_rect(fb.TEXT, pymupdf.Rect(150, 190, 150, 190), page)
    assert inside in page and inside.width == 160
    flipped = fb.normalize_rect(fb.TEXT, pymupdf.Rect(100, 100, 50, 60), page)
    assert flipped == pymupdf.Rect(50, 60, 100, 100)
    radios = fb.normalize_rect(fb.RADIO, pymupdf.Rect(10, 10, 10, 10), page, n_options=3)
    assert (radios.width, radios.height) == (14, 54)
    assert fb.clamp_move((10, 10, 50, 30), -50, 500, page) == (-10, 170)


def test_default_size_applies_whatever_the_shape():
    page = pymupdf.Rect(0, 0, 400, 400)
    point = pymupdf.Rect(10, 10, 10, 10)
    assert fb.normalize_rect(fb.TEXT, point, page, size=(200, 30)).irect[2:] == (210, 40)
    assert fb.normalize_rect(fb.TEXT, point, page, size=(0, 30)).irect[2:] == (170, 40)   # 0 = type's width
    dragged = pymupdf.Rect(10, 10, 60, 50)
    assert fb.normalize_rect(fb.TEXT, dragged, page, size=(200, 30)).irect == (10, 10, 210, 40)
    assert fb.normalize_rect(fb.TEXT, dragged, page, size=(0, 30)).irect == (10, 10, 60, 40)  # 0 = as drawn
    assert fb.normalize_rect(fb.CHECKBOX, dragged, page, size=(200, 30)).irect == (10, 10, 60, 60)
    assert fb.normalize_rect(fb.TEXT, dragged, page).irect == (10, 10, 60, 50)             # option off
    assert fb.normalize_rect(fb.TEXT, pymupdf.Rect(390, 390, 390, 390), page, size=(200, 30)) in page


def test_redo_keeps_later_commands_valid():
    """Undo then redo of a field creation must give the field back its xref, or the
    redo of a command that follows (filling it) would point at a field that is gone."""
    document = blank()
    command = fb.AddField(0, fb.make_spec(fb.COMBOBOX, "pays", (50, 50, 200, 80), options=["FR", "DE"]))
    document.history.push(command)
    document.history.push(SetFieldValue(0, command.xref, "DE"))
    document.history.undo()
    document.history.undo()
    assert not widgets(document)
    document.history.redo()
    document.history.redo()
    assert widgets(document, "pays")[0].field_value == "DE"


def test_pair_options_are_reduced_to_labels():
    document = blank()
    command = add(document, fb.COMBOBOX, "c", options=["a"])
    page = document.doc[0]
    widget = fb.find(page, command.xref)
    widget.choice_values = [("Option A", "a"), ("Option B", "b")]
    widget.update()
    page = document.doc[0]
    assert fb.spec_of(page, fb.find(page, command.xref))["options"] == ["Option A", "Option B"]


def test_style_roundtrip():
    document = blank()
    style = {"font": "Cour", "fontsize": 14, "color": (1, 0, 0), "fill": None,
             "border": (0, 0.5, 0), "border_width": 3, "align": 2}
    text = add(document, fb.TEXT, "t", style=style)
    box = add(document, fb.CHECKBOX, "c", (50, 150, 64, 164), style={"fill": (1, 1, 0), "border": None})
    radio = add(document, fb.RADIO, "r", (50, 200, 64, 254), options=["a", "b"], style={"color": (0, 0, 1)})
    reloaded = PdfDocument.from_bytes(document.doc.tobytes())
    page = reloaded.doc[0]
    assert fb.spec_of(page, fb.find(page, text.xref))["style"] == fb.make_style(**style)
    spec = fb.spec_of(page, next(w for w in page.widgets() if w.field_name == "c"))
    assert spec["style"]["fill"] == (1.0, 1.0, 0.0) and spec["style"]["border"] is None
    spec = fb.spec_of(page, next(w for w in page.widgets() if w.field_name == "r"))
    assert spec["style"]["color"] == (0.0, 0.0, 1.0)
    # editing keeps the look unless it is changed
    edit = fb.EditField(0, text.xref, {**fb.spec_of(page, fb.find(page, text.xref)), "label": "x"})
    edit.do(reloaded)
    page = reloaded.doc[0]
    assert fb.spec_of(page, fb.find(page, edit.xref))["style"] == fb.make_style(**style)


def test_default_style_is_stable():
    document = blank()
    command = add(document, fb.TEXT, "t")
    page = document.doc[0]
    assert fb.spec_of(page, fb.find(page, command.xref))["style"] == fb.make_style()

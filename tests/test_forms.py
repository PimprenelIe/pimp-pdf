import pymupdf

from pimppdf import forms
from pimppdf.annotations import SetFieldValue, find_widget
from pimppdf.document import PdfDocument


def make_form() -> PdfDocument:
    doc = pymupdf.open()
    page = doc.new_page()

    def add(name, y, ftype=pymupdf.PDF_WIDGET_TYPE_TEXT, **attrs):
        w = pymupdf.Widget()
        w.field_name, w.field_type = name, ftype
        w.rect = pymupdf.Rect(100, y, 300, y + 20)
        for key, value in attrs.items():
            setattr(w, key, value)
        page.add_widget(w)

    add("a", 50)
    add("b", 80)
    add("sum", 110, script_calc='event.value = Number(this.getField("a").value) + '
                                'Number(this.getField("b").value);')
    add("dup", 140)
    add("dup2", 170)
    add("ro", 200, field_flags=forms.FLAG_READONLY)
    add("comb", 230, field_flags=forms.FLAG_COMB, text_maxlen=6)
    add("date", 260, script_format='AFDate_FormatEx("dd/mm/yyyy");')
    add("pct", 320, script_format="AFPercent_Format(1,0);")
    add("num", 290, script_format='AFNumber_Format(2,0,0,0,"",true);')
    return PdfDocument.from_bytes(doc.tobytes())


def xref(document, name):
    return next(w.xref for w in document.doc[0].widgets() if w.field_name == name)


def value(document, name):
    return next(w.field_value for w in document.doc[0].widgets() if w.field_name == name)


def test_flags_and_kinds():
    d = make_form()
    widgets = {w.field_name: w for w in d.doc[0].widgets()}
    assert forms.is_readonly(widgets["ro"]) and not forms.is_readonly(widgets["a"])
    assert forms.comb_cells(widgets["comb"]) == 6
    assert forms.text_kind(widgets["date"]) == "date"
    assert forms.text_kind(widgets["num"]) == "number"
    assert forms.date_format(widgets["date"]) == "%d/%m/%Y"


def test_normalize_text():
    d = make_form()
    widgets = {w.field_name: w for w in d.doc[0].widgets()}
    assert forms.normalize_text(widgets["num"], "3,5") == "3.50"
    assert forms.normalize_text(widgets["date"], "5/3/2026") == "05/03/2026"
    for bad_widget, bad in (("num", "abc"), ("date", "31/02/2026")):
        try:
            forms.normalize_text(widgets[bad_widget], bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_calculation_follows_inputs_and_undo():
    d = make_form()
    d.history.push(SetFieldValue(0, xref(d, "a"), "2"))
    d.history.push(SetFieldValue(0, xref(d, "b"), "3.5"))
    assert value(d, "sum") == "5.5"
    d.history.undo()
    assert value(d, "sum") == "2"


def test_evaluate_calc_variants():
    values = {"x": 4.0, "y": 2.0}.get
    assert forms.evaluate_calc('AFSimple_Calculate("SUM", new Array("x","y"));', lambda n: values(n, 0)) == 6
    assert forms.evaluate_calc('AFSimple_Calculate("PRD", new Array("x","y"));', lambda n: values(n, 0)) == 8
    assert forms.evaluate_calc('event.value = this.getField("x").value * 2 - 1;', lambda n: values(n, 0)) == 7
    assert forms.evaluate_calc('event.value = app.alert("x");', lambda n: 0) is None


def test_same_name_fields_stay_in_step():
    doc = pymupdf.open()
    page = doc.new_page()
    for y in (50, 100):
        w = pymupdf.Widget()
        w.field_name, w.field_type = "twin", pymupdf.PDF_WIDGET_TYPE_TEXT
        w.rect = pymupdf.Rect(100, y, 300, y + 20)
        page.add_widget(w)
    d = PdfDocument.from_bytes(doc.tobytes())
    first, second = [w.xref for w in d.doc[0].widgets()]
    d.history.push(SetFieldValue(0, first, "bonjour"))
    assert find_widget(d.doc[0], second).field_value == "bonjour"
    d.history.undo()
    assert find_widget(d.doc[0], second).field_value in ("", None)


def test_calculation_on_another_page_does_not_break_edits():
    doc = pymupdf.open()
    for name, script in (("n", None), ("total", 'AFSimple_Calculate("SUM", new Array("n"));')):
        page = doc.new_page()
        w = pymupdf.Widget()
        w.field_name, w.field_type = name, pymupdf.PDF_WIDGET_TYPE_TEXT
        w.rect = pymupdf.Rect(100, 50, 300, 70)
        if script:
            w.script_calc = script
        page.add_widget(w)
    d = PdfDocument.from_bytes(doc.tobytes())
    page0, page1 = d.doc[0], d.doc[1]
    d.history.push(SetFieldValue(0, next(page0.widgets()).xref, "7"))
    assert next(page1.widgets()).field_value == "7"


def test_percent_keeps_its_sign():
    d = make_form()
    pct = next(w for w in d.doc[0].widgets() if w.field_name == "pct")
    assert forms.text_kind(pct) == "percent"
    assert forms.normalize_text(pct, "12") == "12.0%"
    assert forms.normalize_text(pct, "12,5 %") == "12.5%"
    assert forms.to_number("12.5%") == 12.5


def test_reset_form_is_one_undo_step():
    d = make_form()
    from pimppdf.annotations import ResetForm
    d.history.push(SetFieldValue(0, xref(d, "a"), "2"))
    d.history.push(SetFieldValue(0, xref(d, "b"), "3"))
    d.history.push(ResetForm())
    assert value(d, "a") in ("", None) and value(d, "sum") == "0"
    d.history.undo()
    assert (value(d, "a"), value(d, "b"), value(d, "sum")) == ("2", "3", "5")


def test_button_actions():
    doc = pymupdf.open()
    page = doc.new_page()
    for name, script in (("p", "this.print();"), ("al", 'app.alert("Salut");'), ("x", "")):
        w = pymupdf.Widget()
        w.field_name, w.field_type = name, pymupdf.PDF_WIDGET_TYPE_BUTTON
        w.rect = pymupdf.Rect(10, 10 + 30 * len(name), 100, 30 + 30 * len(name))
        if script:
            w.script = script
        page.add_widget(w)
    d = PdfDocument.from_bytes(doc.tobytes())
    acts = {w.field_name: forms.button_action(d.doc, w) for w in d.doc[0].widgets()}
    assert acts["p"] == ("print", "") and acts["al"] == ("alert", "Salut") and acts["x"] is None

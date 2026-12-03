import pymupdf

from pimppdf.transcribe import page_to_markdown

LEFT = ("Le premier paragraphe de la colonne gauche est assez long pour être "
        "réparti sur plusieurs lignes par la mise en page du document.")
LEFT2 = "Deuxième paragraphe à gauche, lui aussi sur plusieurs lignes de texte courant."
RIGHT = ("La colonne droite commence ici et continue sur plusieurs lignes "
         "sans retour à la ligne voulu par l'auteur.")


def two_columns() -> pymupdf.Page:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 70), "Titre du document", fontsize=24, fontname="hebo")
    page.insert_text((60, 110), "Introduction", fontsize=16, fontname="hebo")
    page.insert_textbox(pymupdf.Rect(60, 130, 280, 185), LEFT, fontsize=11)
    page.insert_textbox(pymupdf.Rect(60, 192, 280, 240), LEFT2, fontsize=11)
    page.insert_textbox(pymupdf.Rect(315, 130, 535, 240), RIGHT, fontsize=11)
    page.insert_text((60, 450), "Conclusion générale", fontsize=11, fontname="hebo")
    page.insert_textbox(pymupdf.Rect(60, 460, 535, 520),
                        "- premier point de la liste\n- second point qui est un peu plus long", fontsize=11)
    page.insert_text((290, 820), "3", fontsize=9)
    page.parent._keep = doc  # keep the document alive with the page
    return page


def test_two_columns_order_paragraphs_headings():
    md = page_to_markdown(two_columns())
    lines = md.strip().split("\n\n")
    assert lines[0] == "# Titre du document"
    assert lines[1] == "## Introduction"
    # left column fully before right column, each paragraph on a single line
    assert lines[2] == LEFT
    assert lines[3] == LEFT2
    assert lines[4] == RIGHT
    assert lines[5].startswith("### Conclusion")
    assert lines[6] == "- premier point de la liste\n- second point qui est un peu plus long"
    assert "\n3\n" not in md  # page number dropped


def test_hyphenated_paragraph_is_rejoined():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((60, 80), "Une phrase coupée par un trait d'union en fin de ligne, la typo-", fontsize=11)
    page.insert_text((60, 94), "graphie doit être recollée correctement.", fontsize=11)
    md = page_to_markdown(page)
    assert "typographie doit" in md
    assert md.count("\n") == 1


def test_header_crossing_gutter_and_bold_labels():
    """Running header straddling the gutter must not prevent column detection."""
    doc = pymupdf.open()
    for n in range(4):
        page = doc.new_page(width=595, height=842)
        page.insert_text((57, 52), "Par Auteur - Titre de la campagne longue", fontsize=14)
        page.insert_text((450, 52), f"Chapitre {n}", fontsize=10)
        for x, name in ((57, "Gauche"), (309, "Droite")):
            y = 110
            for label in ("Nom", "Description", "Personnalité"):
                page.insert_text((x, y), f"{label} :", fontsize=10, fontname="hebo")
                page.insert_text((x + 80, y), f"{name} {label.lower()}", fontsize=10)
                y += 14
        page.insert_text((292, 780), str(n + 1), fontsize=9)
    from pimppdf.transcribe import doc_style
    style = doc_style(doc)
    md = page_to_markdown(doc[2], style)
    paras = md.strip().split("\n\n")
    assert "Titre de la campagne" not in md and "Chapitre" not in md
    assert [p.split()[-1] for p in paras] == [
        "nom", "description", "personnalité"] * 2
    assert paras[0].endswith("Gauche nom") and paras[3].endswith("Droite nom")
    assert not md.rstrip().endswith("3")

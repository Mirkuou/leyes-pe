from leyes_pe.ingestion.provisions import (
    detect_partial,
    is_citation_block,
    resolve_origin,
)


class TestIsCitationBlock:
    def test_amending(self):
        assert is_citation_block("DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS")

    def test_singular_repealing_clause(self):
        assert is_citation_block("DISPOSICIÓN COMPLEMENTARIA DEROGATORIA")

    def test_replacing_clause(self):
        assert is_citation_block("DISPOSICIONES SUSTITUTORIAS")

    def test_endings_do_not(self):
        assert not is_citation_block("DISPOSICIONES COMPLEMENTARIAS FINALES")

    def test_transitory_ones_do_not(self):
        assert not is_citation_block("DISPOSICIONES FINALES Y TRANSITORIAS")

    def test_none_does_not(self):
        assert not is_citation_block(None)


class TestDetectPartial:
    def test_ellipsis_ascii(self):
        assert detect_partial("Primer párrafo.\n(...)\nÚltimo párrafo.")

    def test_ellipsis_unicode(self):
        assert detect_partial("texto (…) texto")

    def test_without_ellipsis(self):
        assert not detect_partial("El descanso vacacional puede reducirse.")


class TestResolveOrigin:
    def test_clause_with_statute(self):
        context_text = (
            "Modifícase el artículo 42 de la Ley Nº 26636, Ley Procesal del "
            "Trabajo, en los siguientes términos:"
        )
        assert resolve_origin("Artículo 42.- ...", context_text) == ("LEY", "26636")

    def test_clause_with_legislative_decree(self):
        context_text = "Incorpórase el artículo 45 al Decreto Legislativo Nº 635, Código Penal:"
        assert resolve_origin("cualquier texto", context_text) == ("DECRETO LEGISLATIVO", "635")

    def test_without_mention_returns_none(self):
        assert resolve_origin("Será reprimido con pena privativa...", "") is None

    def test_the_mention_in_its_own_text_counts_too(self):
        text = (
            "Sustitúyese el texto del artículo 7 de la Ley Nº 29571, "
            'Código de Protección y Defensa del Consumidor: "En cualquier '
            'procedimiento contencioso..."'
        )
        assert resolve_origin(text, "") == ("LEY", "29571")

    def test_the_clause_wins_when_both_sources_name_different_laws(self):
        context_text = "Modifícase el artículo 5 de la Ley Nº 26636, Ley Procesal del Trabajo:"
        text = (
            "Artículo 5.- Las salas laborales tramitan conforme al artículo 12 de la Ley Nº 29571."
        )
        assert resolve_origin(text, context_text) == ("LEY", "26636")

    def test_the_number_suffix_is_not_lost(self):
        assert resolve_origin("", "conforme al Decreto Supremo Nº 016-2025-IN") == (
            "DECRETO SUPREMO",
            "016-2025-IN",
        )

    def test_the_kind_split_by_the_line_break_is_normalized(self):
        assert resolve_origin("", "del Decreto\nSupremo Nº 001-2018-MIMP") == (
            "DECRETO SUPREMO",
            "001-2018-MIMP",
        )

    def test_resolution_loses_the_accent_as_in_the_catalog(self):
        assert resolve_origin("", "de la Resolución Ministerial Nº 010-2020-TR") == (
            "RESOLUCION MINISTERIAL",
            "010-2020-TR",
        )

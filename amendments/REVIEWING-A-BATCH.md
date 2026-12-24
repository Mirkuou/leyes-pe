# Reviewing candidates: changes that El Peruano's consolidated PDF does not include

A guide for each reviewer, with the batch number **N** they were given.
The Postgres database must be running. Everything runs from the project root, in bash:

    PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe ...

## What you have to do

Your batch is `data/revision/batch-N.json` (made by `amendments/batches.py repartir`).
Each candidate has: `norma` (the law in the database, «TIPO NUMERO»), `cambia` (the law that would amend
it), `fecha`, `ref` (its reference in the official gazette, e.g. `NL/1314999-1`), `pendientes` (articles
the database does not reflect, with «dice el X%» = how much of the new wording is already in the database)
and `clausulas` (the passage that triggered the detection).

**They are candidates, not findings.** The detector is often wrong. For each one, decide between:

1. **Real gap** → prepare the entry (see below) in `proposals-N.json`.
2. **Discard** → write it in `discards-N.json` with the reason.

A gap is real only if all three are true:
- The law really **changes** that article of that law (it does not just cite it, change another law with a
  similar name, or change the regulation instead of the law).
- It is **already in force** today. `draft.py` shows the sentences about entry into force; if it waits
  for a future date or for a regulation that cannot be found, discard it with `revisar_desde` (if there is
  a date) and the reason.
- **No later change superseded it** that the database does have: look at the «(*) … publicada el …» notes
  of the article in the database. If the database already has a later wording of that article or paragraph,
  the old change is not needed (discard: «superado por …»). If the database already has the new text, even
  without a note, discard it too («ya está»).

## Tools

To see a candidate (text in the database, official passage, entry into force and draft):

    PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe amendments/draft.py "DECRETO LEGISLATIVO" 635 46-B NL/1268120-1

- The article number goes **as it is in the database** (`46-B`, `DCF-Segunda`, `DCT-Única`).
  To see what the articles of a law are called:

      PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe amendments/batches.py articulos "DECRETO SUPREMO" 009-2016-MIMP
- If the draft is good, add it **to your file** (never to `amendments/amendments.json`):

      ... draft.py "TIPO" NUMERO ART REF --anotar --archivo data/revision/proposals-N.json

  If your file already has an entry for that article, the new change goes on top of it: apply the changes to
  one article **in date order**.
- If the draft is not usable (a change to one paragraph or item, «encajar a mano» (fit by hand), text
  without quotes, a note with «…»), build the entry by hand with a small Python script that reads the text
  from the database (`draft.article_in_the_database(kind, number, art)`), makes the exact replacement and
  writes to your file. For the fingerprint: `from aplicar import huella` (with
  `sys.path.insert(0, 'amendments')`).
- Full text of a law in the gazette: `gazette.text("NL", "1314999-1")`; if its accents are lost
  («art\ufffdculo»), copy the text from `diario.pdf("NL", "1314999-1")` (draft.py already does this).

## Format of an entry (`proposals-N.json`, JSON list, indent=1, ensure_ascii=False)

    {"tipo": "...", "norma": "...", "articulo": "...",
     "fuentes": ["https://busquedas.elperuano.pe/dispositivo/NL/1314999-1"],
     "antes": "<sha256 of the current text in the database>" | null if the article is new,
     "after_the": "<article it goes after>"   (only if it is new),
     "texto": "<the WHOLE article as it must end up>"}

- The text is **copied** from the official law, never written by you. If only one paragraph changes, the
  rest of the article is what the database already has, and the note goes right below the change:
  «(*) Numeral modificado por el artículo 2 de la Ley N° 30076, publicada el 19 de agosto de 2013.»
- Whole article: title on the first line (as in the database), the text, and at the end
  «(*) Artículo modificado por el artículo N de la Ley N° X, publicada el D de mes de AAAA.»
  (decrees: «del Decreto Legislativo N° …, publicado el …»; add Edición Extraordinaria if the reference
  starts with EX/).
- Repeal: the text is just the note: «(*) Artículo derogado por …».
- Every new note ends with this exact mark:
  «[Añadido desde el diario oficial: el PDF consolidado de El Peruano aún no lo recoge.]»

## Format of a discard (`discards-N.json`)

    {"norma": "<as in the candidate>", "ref": "<the candidate's ref>",
     "motivo": "<one clear sentence in Spanish>", "revisado": "<today's date>",
     "revisar_desde": "AAAA-MM-DD"   (only if it takes effect on a future date)}

## Known traps

- **Textos únicos** (TUO, consolidated texts: D.S. 004-2020-MIMP for Ley 30364, D.S. 003-2021-JUS for the
  Código de Ejecución Penal, D.S. 006-2026-JUS for Ley 27444, etc.) renumber their articles: the amending law
  cites the number in the original law; in the database, the equivalent article has the note «(Texto según el
  artículo N de la Ley …)» or «(Artículo N en el …)». Find that one and put the change there. A TUO approved
  after the change already includes it.
- The regulation of the Ley General de Pesca (D.S. 012-2001-PE) is split: some of its articles are under the
  law `NO IDENTIFICADA` `EP-51-2`.
- A decree that approves a regulation repeats numbers: «artículo 3 del decreto» is not «artículo 3 del
  reglamento».
- Budget and public debt laws almost always make exceptions or suspend something for a year; they do not
  amend. Discard them unless they say «modifícase … en los términos siguientes».
- **Do not explain anything inside the text.** None of your own sentences go in the article. If a formula came
  out as an image, write «[La fórmula se publicó como imagen en el diario oficial: véase la fuente.]»; do not
  deduce it from the context.
- If the law is missing a whole block (all its transitional provisions, an article cut off mid-sentence), it
  is not a gap: it is the PDF reader. Write it in the summary, without a discard.
- If you are really in doubt, discard it with the reason «DUDA: …» instead of making something up.

## Rules

- Do not write to the database or to any project file; only to your two files in `data/revision/`. Do not
  print the contents of `.env`.
- The machine is short on resources: one Python process at a time, nothing heavy, and do not run `gaps.py`
  or `leyes` (CLI).
- When you finish, hand in a short summary in Spanish: how many real gaps and how many discards, the list
  of proposed entries (law, article, ref) and your doubts.

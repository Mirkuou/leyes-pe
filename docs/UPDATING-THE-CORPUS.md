# Updating the `leyes-pe` corpus

## What this is

How to bring the corpus of laws up to date, how to add laws to it, and **the five flags that give no error when you forget them**: the command reports a plausible number and has done nothing.

## What to do, depending on what is needed

First of all: `docker start leyes-pe-db`. Everything runs from the project root with `.venv/Scripts/python.exe` and `.venv/Scripts/leyes.exe`.

| Needed | Do this |
|---|---|
| Bring it up to date | The five steps below, in order |
| Add law X | If it is in the collection: `leyes ingerir --ids`. If not: `amendments/add_amendment.py` |
| Is anything missing? | Steps 1, 2 and `rulings.py revisar`, without writing anything, and report |
| The parser or the model changed | Go straight to "The sequence" |

### 1. New documents in the collection

```bash
python amendments/collection.py
```

It compares the ~156 documents of «Normas Legales Actualizadas» (El Peruano's collection of consolidated laws) with the database, shows the new ones and prints the command to load them. This is the preferred source: the text comes consolidated, with the `(*)` notes.

### 2. Changes the PDFs do not include

**«Actualizado al 22/03/2025» does not mean that everything is there.** The PDF of D. Leg. 1439 with that date had missed two 2024 laws, the one of the Código Penal from November 2026 went back on two articles, and the one of D. Leg. 1350 (Migraciones) was still at September 2025.

```bash
python amendments/gaps.py --desde AAAAMMDD      # since the last review: minutes
python amendments/gaps.py                       # everything since 2006: hours the first time
python amendments/gaps.py --norma "LEY 27972"   # just one
```

It asks El Peruano's archive which laws and decrees cite each law, reads their text and lists the articles they change that the database knows nothing about, with «dice el X %»: how much of the new wording is already in the database. It writes `data/gazette/gaps.json`. The texts are kept in `data/gazette/`, so the second run uses the cache.

**They are candidates, not findings**: many are false alarms (citations, regulations, one-year exceptions, changes not yet in force). Look at each one with `draft.py` (step 3) and check:

1. That it really amends **that** law, and does not just cite it, change its regulation or make a one-year exception to it (budget laws).
2. That it is **already in force**. `draft.py` shows the law's sentences about entry into force: «entra en vigencia el 1 de enero de 2027», «una vez implementadas las funcionalidades informáticas», «al día siguiente de que se adecúe el reglamento». Read the whole provision: sometimes it postpones only **one** of the amendments, not the whole law.
3. That no later change superseded it: the article's `(*)` notes in the database say which wording it has.

What you discard goes into `amendments/discards.json` with its reason, and `gaps.py` does not list it again. If the reason is a date, add `"revisar_desde": "2027-01-01"`: it comes back on its own that day.

**With many candidates**, split them by law among several reviewers:

```bash
python amendments/batches.py repartir 3          # data/revision/batch-N.json
#   each reviewer follows amendments/REVIEWING-A-BATCH.md with their N and writes only proposals-N.json and discards-N.json
python amendments/batches.py verificar           # fingerprint, place, mark, and that each new line is in the official law
python amendments/batches.py juntar --escribir   # into amendments.json and discards.json
```

`verificar` catches what a reviewer wrote instead of copying. Read their doubts anyway: one reviewer deduced a formula that the PDF had as an image.

**If a law is missing a whole block** (all its transitional provisions, an article cut off mid-sentence), it is not a gap: the PDF reader did not recognise the heading. Fix it in `src/leyes_pe/ingestion/article_body.py`, not with amendments:

1. See how it is written in `data/extracted_text/`: «Primera:», «Primera / Disposición / Transitoria:», «Ar tículo 13».
2. Change the pattern and **compare the old reader with the new one on all the texts** with `amendments/compare_reader.py --textos`. Each rule that opens headings also catches citations in the middle of a sentence («…establecidas en la / Sétima Disposición Complementaria»): read whatever is new before accepting it.
3. Add a test with the case, re-ingest only the documents that change (`--reingerir`, without `--forzar-descarga`) and run `apply_amendment.py --escribir` again.

**If words come out split** («perso- nas»), the reader does not know them whole. Rebuild its list with `python amendments/words.py` (or add them to its `BY_HAND`) and re-ingest those documents. If that changes an article corrected by hand, `apply_amendment.py` marks it «REVISAR»: compare both texts and write the new fingerprint.

Write down the date of each review: the next one starts from it.

### 3. Adding a change by hand

```bash
python amendments/draft.py "DECRETO LEGISLATIVO" 1350 15 NL/2484948-3            # shows it
python amendments/draft.py "DECRETO LEGISLATIVO" 1350 15 NL/2484948-3 --anotar   # writes it down
```

It shows the article in the database with its fingerprint, the entry into force of the law that changes it, the official passage with the new wording, and a draft with the note «(*) Artículo modificado por el artículo 3 del Decreto Legislativo N° 1720, publicado el 7 de febrero de 2026». If the change is to numbered paragraphs («(…) 15.8 …»), it puts them in place with their note below. If it says «encajar a mano» (fit by hand: paragraphs, lettered items), build the text by hand. With `--anotar` it adds it to `amendments/amendments.json`; if there was already an entry for that article, the change goes on top of it.

Each entry of `amendments/amendments.json`:

| Field | What it is |
|---|---|
| `tipo`, `norma`, `articulo` | As they are in the database: `LEY`, `27972`, `DCF-Segunda` |
| `antes` | SHA-256 of the text in the database today; `null` if the article is new |
| `despues_de` | Only if it is new: which article it goes after |
| `texto` | The **whole** article, with the note `(*) … modificado por el artículo N de la …, publicada el …` and the final mark «[Añadido desde el diario oficial: el PDF consolidado de El Peruano aún no lo recoge.]» |
| `fuentes` | Addresses in the gazette, `https://busquedas.elperuano.pe/dispositivo/NL/2583679-2` |

The text is **copied** from the law that made the change, never written by you or taken from a summary. If the gazette page has lost its accents («art\ufffdculo»), the text comes from the PDF (`draft.py` does this on its own). If only one numbered paragraph changes, the rest of the article is what the database already has. The `(*)` note is what gives the status «modificado» or «derogado»: without it, the article stays «vigente».

**Textos únicos (TUO, consolidated texts) and codes**: the amending law cites the original law (art. 65 of D. Leg. 654), and in the database the article has another number (73 of the TUO). The equivalent one has «(Artículo 65 en el Decreto Legislativo N° 654)» or «(Texto según el artículo 65 …)». `gaps.py` already takes this into account.

```bash
python amendments/apply_amendment.py                 # dry run
python amendments/apply_amendment.py --escribir
```

If it says `REVISAR`, El Peruano has already changed that article: compare them, and if it now includes the change, remove the entry. Before `--escribir`, save the texts that will be overwritten in `data/respaldo-*`.

### 4. Adding a law that is not in the collection

```bash
python amendments/add_amendment.py EX/2559163-1               # dry run: shows the articles
python amendments/add_amendment.py EX/2559163-1 --escribir
```

The reference is the gazette's: it is in the law's address at `busquedas.elperuano.pe`. It is written down in `amendments/added.json`, and `--todas --escribir` puts them back if the database is rebuilt.

- **Repeated numbers**: a decree and the regulation it approves both start at «Artículo 1». With `--inicio "REGLAMENTO DE LA LEY"` only the regulation is taken.
- **The gazette gives the text as it was on the day it was published**, without later changes. For a recent law that is enough; for an old one, after saving it, run `gaps.py --norma "LEY 12345"` and move its changes to `amendments.json`. If there are many, it is better not to add it than to have it out of date, and to say so.
- The gazette has text since 2006. For 2014 it only keeps three laws.

### 5. Rulings of the Tribunal Constitucional (constitutional court)

The court strikes down laws, or words of a law, and neither the PDFs nor `gaps.py` reflect it until much later.

```bash
python amendments/rulings.py revisar AAAA-MM-DD     # since the last review: seconds
python amendments/rulings.py publicada 00018-2025-PI/TC 2026-07-21   # the day it came out in El Peruano
python amendments/rulings.py cargar                 # rebuilds the tables
```

`revisar` shows the operative part of the unconstitutionality rulings on national laws that are not recorded yet. For each one that touches an article in the database:

1. **Record it in `amendments/rulings.json`**: `anulado`, `anulado_en_parte` or `interpretado` (it strikes nothing down, but requires the article to be read in a certain way), with a `detalle` of one or two sentences for whoever reads the article. `cargar` moves it to the database and the MCP server shows it before the text.
2. **If it strikes down words, correct the text** in `amendments.json`, as in step 3: replace what was struck down with «[…]», followed by the note «(*) La frase «…» fue declarada inconstitucional por la Sentencia del Tribunal Constitucional recaída en el Expediente …, publicada el …. [Añadido desde la sentencia: el PDF consolidado de El Peruano aún no lo recoge.]». If there was already an entry for that article, change its `texto` and leave its `antes`.

- **Write «fue declarada inconstitucional», not «declaró inconstitucional»**: with the second, the extractor understands that the previous amendment was struck down and deletes its fact.
- **Striking down does not bring anything back**: what the struck-down law had repealed or changed does not return (Ley 31307, art. 82). If the ruling does not say which text remains, the note does not either.
- **«Infundada» (dismissed) does not mean "nothing to do"**: some rulings interpret, and some are misclassified. And «FALLO … nuestro voto es» is an individual opinion, not the ruling.
- Check that the article still has the wording that was struck down: often another law changed it later.
- After re-ingesting a document, run `cargar` again.

It does not cover the Poder Judicial (ordinary courts) rulings that strike down decrees (acción popular).

### After any of the last four

There is new text: `indexar` → `embeber` → `hechos --reconstruir` → `vigencia --reconstruir` → `doctor` → `eval/measure.py`, as in "The sequence". `embeber` is the heavy one and only computes what changed; on a modest PC, use `nice -n 15` and `OMP_NUM_THREADS=4`.

## The rule that decides the flags

**Do not decide by which code you touched. Decide by what `ingerir` tells you.**

What forces a rebuild is that **the text of an existing article changes under the same `articulo.id`**. That happens in two ways:

- you touched the parser or the extractor, **or**
- El Peruano **reconsolidated** a law: it rewrites the whole text after an amendment

`_synchronize_article_body` **keeps the `id`** on purpose: deleting it would cascade to the relations that *other* laws created against that article, and those cannot be rebuilt from this law's text. The price is that the derived tables still hang from an `id` whose text is no longer the same.

```
If `ingerir` reports  se pidieron y vinieron DISTINTOS: > 0
   -> `hechos --reconstruir` and `vigencia --reconstruir` are REQUIRED,
      even if you have not touched a line of code.

If DISTINTOS = 0 and only new documents came in
   -> the normal runs are enough: there is only something to add, nothing to remove.
```

**When in doubt, rebuild: it is cheap.** Both runs read the 27,949 articles anyway, and all `--reconstruir` adds is a `DELETE` in the same transaction. Both tables are derived entirely from `articulo.texto`.

### What corrects itself and what does not

| Derived table | Does it heal itself after a reconsolidation? |
|---|---|
| `articulo_embedding` | **Yes.** The text's fingerprint expires the vector and `embeber` recomputes it, counting it under `recalculados` |
| `relacion` | **No**, but `leyes vigencia` **detects it and warns** by comparing the two sets |
| `hecho_vigencia` | **No, and nothing warns you.** `leyes hechos` only inserts and its report does not count orphans |

### And if you changed the embedding model

All of the above **plus** deleting the old model's vectors: the fingerprint detects that the text changed, not that the model did. The model name is part of the row's identity, so a new model starts from zero: 2.2 hours.

## The sequence

```bash
$env:PYTHONIOENCODING = "utf-8"          # PowerShell; in bash, export

leyes doctor                              # 1. BEFORE. It must exit 0 with zero drift
leyes catalogo                            # 2. the SPIJ CSV, twice a year
leyes ingerir --ids <lista> --reingerir --forzar-descarga
python amendments/apply_amendment.py --escribir    #    reloading a PDF brings back ITS text: this restores the manual changes
leyes indexar                             # 3. the GIN index
leyes embeber                             # 4. recomputes those whose text changed
leyes hechos [--reconstruir]              # 5. the (*) notes   <- see the rule above
leyes vigencia [--reconstruir]            # 6. the graph and the status
leyes doctor                              # 7. AFTER. Look at the drift before fixing it
python eval/measure.py                      # 8. did recall move?
```

## The five flags that give no error when forgotten

### 1. `--forzar-descarga`: without it the source is not looked at again

The cache key is `sha256(url)` and a document's URL **is stable**. Without the flag, re-ingesting re-parses **the bytes of the last download**, reports `reingeridas: N` and cannot change a comma.

The portal has **no** `ETag`, `Last-Modified` or date on the document's page (checked on 2026-08-04). There is no way to know whether a document changed without downloading it, so the operator has to decide.

The output tells four things apart:

```
no se volvieron a pedir, se sirvió la caché:      N   <- "I did not look"
se pidieron y vinieron IGUALES a lo cacheado:     N   <- "I looked and it has not changed"
se pidieron y vinieron DISTINTOS:                 N
se pidieron por primera vez, no había caché:      N
```

**«No se volvieron a pedir» (not requested again) is NOT "they have not changed".**

### 2. `--reingerir` and not `TRUNCATE`, or you lose 2.2 hours

`TRUNCATE norma CASCADE` cascades to the **55,717 embeddings**, and recreating them takes **2.2 hours of CPU** without a GPU.

`--reingerir` matches articles by number and **keeps the article's `id`**, so the vectors survive and `embeber` only computes what is missing. Measured: 176 new articles in 50 seconds.

Keeping the `id` also saves the relations that **other laws** created against those articles, which cannot be rebuilt from this law's text.

### 3. `hechos --reconstruir` when the extractor changed

A normal run of `leyes hechos` **only adds, never removes**. If an article's text changes, the old facts still point to evidence that no longer exists.

It has happened: **32 orphan facts**, two of them able to hide a live article from the search.

### 4. `vigencia --reconstruir` when the detector changed

The same mechanism on `relacion`. It has happened: the command reported **«0 relaciones nuevas»** while **49 articles in force were still hidden** from the search.

### 5. `doctor` before **and** after, and `--fijar` only on purpose

`doctor` separates **invariants that fail** (non-zero exit code) from **reference values that only report drift**.

- **Before**: if there is already drift, the corpus is not in the state the baseline describes, and nothing that happens later can be attributed to the update. Stop.
- **After**: read the drift **before** fixing it. An article that appears or disappears without explanation is the signal.
- `--fijar` rewrites the baseline with today's values. **Never in a normal run**: a baseline that updates itself detects nothing.
- `--profundo` re-embeds a sample and requires a cosine of ~1. It is the only check that catches a swapped vector.

## If the parser learns a new identity: the orphans remove themselves, but read the reason

When the parser starts to recognise an identity that was already written in the document (`NO IDENTIFICADA EP-120016-0` → `RESOLUCION 039-2013-SUNARP/SN`), `_synchronize_article_body` **cannot** match it: it matches by `(law, number)` and what changed is the law. It creates the new row with all its articles and **the old one stays, just as complete**. Measured: 886 articles stored twice and a `LEY 26639` answering an exact citation with the articles of another regulation.

`ingerir` **removes the old one itself**, in the document's transaction, and only when its five guards pass:

```
7 identidades viejas se retiran, con sus 886 articulos: ...
  Se van por cascada 122 hechos de vigencia.
```

**What you have to read is the other block**, the one listing those that are NOT removed, because each one gives its reason:

```
Atención: N normas quedan huérfanas ... y NO se han retirado:
    id=… norma=… (…): 3 de sus 40 artículos guardan un texto que ninguna
                       identidad que este documento produce hoy tiene
```

| Reason | What it means |
|---|---|
| «N de sus M artículos guardan un texto que…» | **The case that matters.** The split moved: the old one has text that the new one does not. Look at it before deciding anything |
| «es citable y su texto solo está duplicado bajo una identidad NO IDENTIFICADA» | The parser **got worse**: it stopped recognising something it used to read |
| «trae metadatos del catálogo del SPIJ» | It is a catalogue row with the wrong articles. Its articles are surplus, not its identity |
| «relaciones de vigencia apuntan a sus artículos» / «`norma_proyecto`» | Real cascade risk: there are edges that cannot be rebuilt from the text |
| «no tiene articulado» | Nothing to compare, so it is not removed |

If the only different texts are **manual corrections** («[Añadido desde el diario oficial…]»), the law just changed its name: write the new name in `amendments/amendments.json`, set those articles of the old one back to the PDF's text, run `ingerir` again and then `apply_amendment.py --escribir`. This happened with the regulation of the Ley General de Pesca («EP-51-2» → D.S. 012-2001-PE).

If anything was removed, **`hechos --reconstruir` is no longer optional**: the facts of the removed articles were cascaded away and must be rebuilt against the new identity. Otherwise the articles of the citable identity all come out **`vigente`** (the column's default) even if the corpus knows they were amended, and `articulos_modificado` matches the baseline without having computed anything.

## How repeated numbers are stored

| Number | What it is |
|---|---|
| `PROM-2` | Article 2 of the decree that approves the regulation; plain `2` is the regulation's |
| `ANX-2` | Article 2 of an annex that starts again from 1 |
| `citado` | An article of another law, quoted by this one when amending it. It is not served: it goes to `disposicion_citada` |

After loading a new law, look at its article 1 and its article 2: if they talk about «aprobar» or «refrendar», the decree was not separated.

## The list of ids goes stale

**Do not reuse a saved list.** The ids are scattered (they jump from 92 to 10001 and from 110007 to 120007), so `--desde/--hasta` covers 47 of 156 and drags in junk. Ask the updated-laws endpoint for the list.

It has three traps:

| What | Why |
|---|---|
| `120046` | It is the «GUÍA DEL LECTOR» (reader's guide, `NroNorma = 'Guía 00'`), not a law |
| ids **26, 34, 44** | **Withdrawn** editions: the portal still serves them but they are no longer in the collection |
| A count far below 156 | The portal is serving a partial response. **Do not go on**: a short list deletes nothing, but it leaves out whatever it does not mention |

## What to check between steps

| After | Look at | Otherwise |
|---|---|---|
| `catalogo` | `Registros leídos ≈ 22.774` | A **0** means the `\|` separator was not recognised and all 22,774 rows were dropped, with exit code 0 |
| `ingerir` | That the four counts add up, and the documents with different bytes | If `DISTINTOS` is 0 and you expected reconsolidations, either there were none or you did not force the download |
| `ingerir` | The **removed** identities and the **kept** ones, separately | They mean "the duplicate was cleaned up" and "the duplicate is still there". If any were removed, `hechos --reconstruir` is required |
| `embeber` | `recalculados` apart from `embebidos ahora` | `recalculados > 0` means there was new text. If it is 0 after a reconsolidation, the fingerprint is not working |
| `hechos` | The breakdown by action, and `verbos perdidos` | `inclasificables: 0` is **always 0 by construction** and measures nothing; the real figure is `verbos perdidos` |
| `vigencia` | The rejections by cause, not only the ones applied | A `derogado: 0` without a breakdown does not tell "there are none" from "there are some and they are not applied" |
| `doctor` | The exit code **and** the drift | |
| `eval/measure.py` | `cita_exacta` is still **1.000** | If it drops, the search broke. This is the safety net |

## Common mistakes

| Mistake | What happens |
|---|---|
| Re-ingesting without `--forzar-descarga` | It re-parses old bytes and says `reingeridas: N`. The command warns |
| `--forzar-descarga` without `--reingerir` | The ones already ingested are skipped **before** reaching the portal: nothing is downloaded. It also warns |
| `TRUNCATE` to "start clean" | 2.2 hours of embeddings, and the relations from other laws do not come back |
| `doctor --fijar` without reading the drift | It silently absorbs the change and the check stops being useful |
| Freezing the list of ids | It goes stale and leaves out what is new, without warning |
| Skipping `eval/measure.py` | A corpus change can move recall without anyone noticing |

## The principle behind it

All these failures are the same one: **a value that does not tell "done" from "I did not look"**. When a counter says `0`, ask whether it could ever be anything other than `0`.

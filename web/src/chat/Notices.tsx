import { AlertTriangle, FileClock, FileSearch, Info, RotateCcw } from 'lucide-react'
import type { FailedCitation, RepealedEvent, FailureReason } from '../sse/contract'
import { longDate } from './reference'
import { Arrow } from './geometry'
import { CopyButton, SourceLink } from './Articles'
import { cn } from '../ui/cn'

const BOX = 'mb-4 rounded-xl border p-4 shadow-sm sm:p-5'
const NEUTRAL_BOX = 'border-border bg-card'
const HEADLINE = 'text-[18px] leading-snug font-semibold tracking-tight text-foreground'

const PROVENANCE: Record<RepealedEvent['provenance'], string> = {
  nota_del_editor: 'Consta en la nota del editor del texto consolidado',
  clausula_derogatoria: 'Consta en la cláusula derogatoria de la norma que lo derogó',
  sin_constancia: 'Está derogado y no consta por qué',
}

export function RepealedNotice({ notice }: { notice: RepealedEvent }) {
  return (
    <section className={cn(BOX, NEUTRAL_BOX)}>
      <header className="mb-2 flex items-start gap-2.5">
        <FileClock
          aria-hidden="true"
          className="mt-0.5 h-[18px] w-[18px] shrink-0 text-muted-foreground"
        />
        <h2 className={HEADLINE}>{notice.article.reference} está derogado.</h2>
      </header>

      <p className="mb-3 text-[14px] leading-relaxed text-foreground/85">
        No se redacta una respuesta sobre este artículo, y no es que no se encuentre: se sabe
        qué lo derogó y cuándo. Conserva su número y su sitio aquí abajo, porque puede hacer
        falta leerlo, pero ya no rige.
      </p>

      <p className="mb-3 flex flex-wrap items-center gap-x-2.5 gap-y-1 rounded-lg border border-border bg-muted/50 px-3 py-2 text-[13px]">
        <span className="inline-flex text-muted-foreground">
          <Arrow action="derogado" />
        </span>
        <span className="text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">
          Derogado por
        </span>
        <strong className="font-semibold text-foreground">
          {notice.repealed_by ?? 'No consta la norma'}
        </strong>
        <span className="text-muted-foreground tabular-nums">
          {longDate(notice.date)}
        </span>
      </p>

      {notice.note ? (
        <blockquote className="mb-3 rounded-r-lg border-l border-border bg-muted/40 px-3 py-2.5 text-[14px] leading-relaxed text-foreground/85 italic">
          {notice.note}
          <span className="mt-2 block text-[12px] leading-relaxed text-muted-foreground not-italic">
            {PROVENANCE[notice.provenance]} · reproducida entera y sin resumir.
          </span>
        </blockquote>
      ) : (
        <p className="mb-3 rounded-r-lg border-l border-border bg-muted/40 px-3 py-2.5 text-[14px] leading-relaxed text-foreground/85">
          {PROVENANCE[notice.provenance]}.
          <span className="mt-2 block text-[12px] leading-relaxed text-muted-foreground">
            No hay nota del editor que enseñar, y no se sustituye por otra.
          </span>
        </p>
      )}

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <CopyButton article={notice.article} label="Copiar cita con su estado" />
        {notice.article.law.source_url ? (
          <SourceLink url={notice.article.law.source_url} />
        ) : null}
      </div>
    </section>
  )
}

const REASON: Record<FailureReason, { label: string; explains: string }> = {
  no_recuperada: {
    label: 'Sin artículo detrás',
    explains:
      'El modelo la escribió apuntando a un artículo que la búsqueda no trajo. Se descartó antes de enseñarla.',
  },
  no_sostenida: {
    label: 'El artículo no la sostiene',
    explains:
      'El artículo existe y se recuperó, pero el verificador no encontró en él lo que la frase le atribuía.',
  },
  juez_sin_veredicto: {
    label: 'El verificador no supo decidir',
    explains:
      'Es un fallo del instrumento, no del modelo. Se cuenta aparte a propósito y no se presenta como una cita mala.',
  },
}

export function NoAnswerNotice({ failed }: { failed: FailedCitation[] }) {
  return (
    <section className={cn(BOX, NEUTRAL_BOX)}>
      <header className="mb-2 flex items-start gap-2.5">
        <FileSearch
          aria-hidden="true"
          className="mt-0.5 h-[18px] w-[18px] shrink-0 text-muted-foreground"
        />
        <h2 className={HEADLINE}>No se pudo responder con citas comprobables.</h2>
      </header>

      <p className="mb-2.5 text-[14px] leading-relaxed text-foreground/85">
        Los artículos que la búsqueda trajo están aquí abajo y son reales: puede que la
        respuesta esté ahí. Lo que no hay es una redacción cuyas citas hayan pasado la
        verificación, y una cita falsa es peor que no responder.
      </p>

      <p className="text-[14px] leading-relaxed text-foreground/85">
        Que no se encuentre <strong className="font-semibold">no significa que no exista</strong>
        . El corpus tiene texto de 297 normas de las 22.647 del catálogo, y la cobertura va de
        2023 a 2026.
      </p>

      {failed.length ? (
        <>
          <p className="mt-4 mb-2 text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">
            Descartadas antes de enseñarlas · {failed.length}
          </p>
          <ul className="grid gap-2.5">
            {failed.map((f) => (
              <li
                key={f.mark}
                className="rounded-lg border border-border bg-muted/40 px-3 py-2.5"
              >
                <h3 className="mb-1 text-[13px] font-semibold text-foreground">
                  {REASON[f.reason].label}
                </h3>
                <p className="text-[13px] leading-relaxed text-muted-foreground">
                  «{f.assertion}»
                </p>
                <p className="mt-1 text-[13px] leading-relaxed text-muted-foreground">
                  {REASON[f.reason].explains}
                </p>
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </section>
  )
}

export function ErrorNotice({
  reason,
  cancelled = false,
  onRetry,
}: {
  reason: string
  cancelled?: boolean
  onRetry?: (() => void) | undefined
}) {
  return (
    <section
      className={cn(BOX, cancelled ? NEUTRAL_BOX : 'border-destructive/45 bg-destructive/8')}
      role={cancelled ? 'status' : 'alert'}
      aria-live="polite"
    >
      <header className="mb-2 flex items-start gap-2.5">
        {cancelled ? (
          <Info
            aria-hidden="true"
            className="mt-0.5 h-[18px] w-[18px] shrink-0 text-muted-foreground"
          />
        ) : (
          <AlertTriangle
            aria-hidden="true"
            className="mt-0.5 h-[18px] w-[18px] shrink-0 text-destructive"
          />
        )}
        <h2 className={HEADLINE}>{cancelled ? reason : 'La consulta se cortó.'}</h2>
      </header>

      {cancelled ? null : (
        <p className="mb-2.5 text-[14px] leading-relaxed text-foreground/85">{reason}</p>
      )}
      <p className="text-[14px] leading-relaxed text-foreground/85">
        No hay nada que leer porque la consulta no llegó a terminar, no porque el corpus
        callara. Eso se distingue a propósito de las salidas que sí son una respuesta del
        sistema.
      </p>

      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="mt-3.5 inline-flex h-9 cursor-pointer items-center gap-2 rounded-lg border border-border bg-card px-3 text-[14px] font-medium text-foreground transition-colors outline-none hover:bg-muted focus-visible:ring-[3px] focus-visible:ring-ring/50"
        >
          <RotateCcw className="h-4 w-4" />
          Reintentar la misma pregunta
        </button>
      ) : null}
    </section>
  )
}

export function SavedNoAnswerNote() {
  return (
    <p className="mb-4 flex items-start gap-2.5 rounded-xl border border-border bg-muted/40 px-3.5 py-3 text-[13px] leading-relaxed text-muted-foreground">
      <Info aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
      <span>
        Esta consulta no dejó respuesta guardada — el aviso que viste no se conserva. Vuelve
        a preguntar para verlo.
      </span>
    </p>
  )
}

import { useId, useState } from 'react'
import { BadgeCheck, Check, ChevronRight, Copy, ExternalLink } from 'lucide-react'
import type { Article, Citation } from '../sse/contract'
import { citationAnchor, hierarchyOf, readableReference, textToCopy } from './reference'
import { cn } from '../ui/cn'

const STATUS_LABEL: Record<Article['status'], string> = {
  vigente: 'Vigente',
  modificado: 'Modificado',
  derogado: 'Derogado',
}

const STATUS_TONE: Record<Article['status'], string> = {
  vigente: 'bg-in-force/15 text-in-force',
  modificado: 'bg-amended/15 text-amended',
  derogado: 'bg-repealed/15 text-repealed',
}

function Pill({ status }: { status: Article['status'] }) {
  return (
    <span
      className={cn(
        'ml-auto shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold',
        STATUS_TONE[status],
      )}
    >
      {STATUS_LABEL[status]}
    </span>
  )
}

export const LINK_CLASS =
  'inline-flex cursor-pointer items-center gap-1.5 rounded-sm text-[13px] text-primary underline decoration-primary/40 underline-offset-4 transition-colors outline-none hover:decoration-primary focus-visible:ring-[3px] focus-visible:ring-ring/50'

export function CopyButton({ article, label }: { article: Article; label: string }) {
  const [copied, setCopied] = useState<boolean | null>(null)

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(textToCopy(article))
      setCopied(true)
    } catch {
      setCopied(false)
    }
    window.setTimeout(() => setCopied(null), 1800)
  }

  return (
    <button type="button" className={LINK_CLASS} onClick={() => void copy()}>
      {copied === true ? (
        <Check className="h-3.5 w-3.5 shrink-0" />
      ) : (
        <Copy className="h-3.5 w-3.5 shrink-0" />
      )}
      {copied === null
        ? label
        : copied
          ? 'Copiado con su estado'
          : 'No se pudo copiar'}
    </button>
  )
}

export function SourceLink({ url }: { url: string }) {
  return (
    <a className={LINK_CLASS} href={url} target="_blank" rel="noreferrer">
      <ExternalLink className="h-3.5 w-3.5 shrink-0" />
      Ver la fuente oficial
    </a>
  )
}

interface CardProps {
  article: Article
  mark?: number | undefined
  ordinal?: number | undefined
  verified?: boolean
  veiled?: boolean
  highlighted?: boolean
  id?: string
}

function Card({
  article,
  mark,
  ordinal,
  verified = false,
  veiled = false,
  highlighted = false,
  id,
}: CardProps) {
  const [isOpen, setIsOpen] = useState(false)
  const bodyId = useId()
  const hierarchy = hierarchyOf(article)
  const long = article.text.trim().length > 320

  return (
    <article
      id={id}
      className={cn(
        'min-w-0 rounded-xl border bg-card p-3.5 shadow-sm transition-shadow sm:p-4',
        highlighted ? 'border-ring ring-[3px] ring-ring/40' : 'border-border',
      )}
    >
      <header className="mb-2 flex flex-wrap items-center gap-2">
        {mark !== undefined ? (
          <span
            aria-label={`Cita ${ordinal ?? mark}`}
            className="inline-flex h-[18px] min-w-[18px] shrink-0 items-center justify-center rounded-md bg-primary/10 px-1 text-[11px] font-semibold text-primary tabular-nums"
          >
            {ordinal ?? mark}
          </span>
        ) : null}
        <h3 className="min-w-0 text-[14px] font-semibold text-foreground">
          {readableReference(article)}
        </h3>
        {verified ? (
          <span
            title="El verificador comprobó esta cita contra el texto del artículo antes de enseñarla"
            className="inline-flex shrink-0 items-center gap-1 rounded-full bg-primary/10 px-2 py-0.5 text-[11px] font-semibold text-primary"
          >
            <BadgeCheck className="h-3 w-3" />
            Verificada
            <span className="sr-only">
              : el verificador comprobó esta cita contra el texto del artículo antes de
              enseñarla
            </span>
          </span>
        ) : null}
        <Pill status={article.status} />
      </header>

      {hierarchy ? (
        <p className="mb-2 text-[12px] text-muted-foreground">{hierarchy}</p>
      ) : null}

      {veiled ? (
        <div className="rounded-lg border border-dashed border-border px-3 py-3 text-center text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">
          Capa histórica · cuerpo retirado
        </div>
      ) : (
        <>
          <div
            id={bodyId}
            className={cn(
              'text-[14px] leading-relaxed break-words whitespace-pre-wrap text-foreground/85',
              long && !isOpen && 'line-clamp-4',
            )}
          >
            {article.text.trim()}
          </div>
          {long ? (
            <button
              type="button"
              className={cn(LINK_CLASS, 'mt-2')}
              aria-expanded={isOpen}
              aria-controls={bodyId}
              onClick={() => setIsOpen((v) => !v)}
            >
              {isOpen ? 'Recoger el artículo' : 'Leer el artículo entero'}
            </button>
          ) : null}
        </>
      )}

      {article.status === 'modificado' ? (
        <p className="mt-2.5 flex flex-wrap gap-x-2 gap-y-1 text-[12px] text-muted-foreground">
          <span className="text-[11px] font-semibold tracking-wider uppercase">
            Anotado
          </span>
          <span className="min-w-0 flex-1">
            El consolidado marca este artículo como modificado; el texto de arriba es el
            vigente tras la modificación.
          </span>
        </p>
      ) : null}

      <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2">
        <CopyButton article={article} label="Copiar cita" />
        {article.law.source_url ? (
          <SourceLink url={article.law.source_url} />
        ) : null}
      </div>
    </article>
  )
}

interface Props {
  articles: Article[]
  citations: Citation[]
  opened: boolean
  onOpen: (opened: boolean) => void
  highlighted?: number | null
  index: number
  ordinals: Map<number, number>
}

export function Articles({
  articles,
  citations,
  opened,
  onOpen,
  highlighted = null,
  index,
  ordinals,
}: Props) {
  const [layer, setLayer] = useState(false)

  if (!articles.length) return null

  const byId = new Map(citations.map((c) => [c.article.id, c]))
  const cited = articles
    .filter((a) => byId.has(a.id))
    .sort(
      (x, y) =>
        (ordinals.get(byId.get(x.id)?.mark ?? 0) ?? 99) -
        (ordinals.get(byId.get(y.id)?.mark ?? 0) ?? 99),
    )
  const remaining = articles.filter((a) => !byId.has(a.id))
  const citedOnes = cited.length
  const repealedCount = articles.filter((a) => a.status === 'derogado').length

  const verified = citations.filter((c) => c.verdict === 'sostiene').length

  const plural = (n: number, one: string, several: string) => (n === 1 ? one : several)
  const summaryText = citedOnes
    ? `${citedOnes} ${plural(citedOnes, 'artículo citado', 'artículos citados')} · ${articles.length} ${plural(articles.length, 'recuperado', 'recuperados')}`
    : `${articles.length} ${plural(articles.length, 'artículo recuperado', 'artículos recuperados')}`

  return (
    <details
      open={opened}
      onToggle={(e) => onOpen((e.currentTarget as HTMLDetailsElement).open)}
      className="mt-4 overflow-hidden rounded-xl border border-border bg-muted/40"
    >
      <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2.5 text-[13px] font-medium text-muted-foreground transition-colors outline-none hover:bg-muted hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:ring-inset sm:px-4 [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden="true"
          className={cn(
            'h-3.5 w-3.5 shrink-0 transition-transform duration-200',
            opened && 'rotate-90',
          )}
        />
        <span className="min-w-0">{summaryText}</span>
        {verified ? (
          <>
            <span className="sr-only"> · </span>
            <span
              title="Citas comprobadas contra el texto de su artículo antes de enseñarse"
              className="ml-auto inline-flex shrink-0 items-center gap-1 font-semibold text-primary"
            >
              <BadgeCheck className="h-3.5 w-3.5" />
              {verified} {plural(verified, 'cita verificada', 'citas verificadas')}
            </span>
          </>
        ) : null}
      </summary>

      <div className="grid gap-3 border-t border-border bg-background/60 p-3 sm:p-4">
        {repealedCount ? (
          <button
            type="button"
            aria-pressed={layer}
            onClick={() => setLayer((v) => !v)}
            className={cn(
              'inline-flex cursor-pointer items-center justify-self-start rounded-full border px-2.5 py-1 text-[11px] font-semibold tracking-wider uppercase transition-colors outline-none',
              'focus-visible:ring-[3px] focus-visible:ring-ring/50',
              layer
                ? 'border-border bg-muted text-foreground'
                : 'border-border text-muted-foreground hover:bg-muted hover:text-foreground',
            )}
          >
            {layer ? 'Ocultar derogados' : 'Mostrar derogados'} · {repealedCount}
          </button>
        ) : null}

        {cited.map((a) => {
          const citation = byId.get(a.id)
          return (
            <Card
              key={a.id}
              article={a}
              mark={citation?.mark}
              ordinal={citation ? ordinals.get(citation.mark) : undefined}
              verified={citation?.verdict === 'sostiene'}
              veiled={a.status === 'derogado' && !layer}
              highlighted={citation !== undefined && citation.mark === highlighted}
              {...(citation ? { id: citationAnchor(index, citation.mark) } : {})}
            />
          )
        })}

        {citedOnes && remaining.length ? (
          <p className="mt-1 text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">
            También recuperados · {remaining.length}
          </p>
        ) : null}

        {remaining.map((a) => (
          <Card
            key={a.id}
            article={a}
            veiled={a.status === 'derogado' && !layer}
          />
        ))}
      </div>
    </details>
  )
}

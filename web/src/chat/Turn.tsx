import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { LoaderCircle, Search, User } from 'lucide-react'
import type { StageName } from '../sse/contract'
import type { Who } from '../auth/session'
import type { TurnState } from '../turn/state'
import { CANCELLED_REASON, expectedPath } from '../turn/state'
import { initialOf } from '../shell/Chip'
import { cn } from '../ui/cn'
import { ordinalsOf } from './reference'
import {
  RepealedNotice,
  ErrorNotice,
  NoAnswerNotice,
  SavedNoAnswerNote,
} from './Notices'
import { CopyAnswerButton, Answer } from './Answer'
import { Articles, LINK_CLASS } from './Articles'
import { citationAnchor } from './reference'

const SAYING: Record<StageName, string> = {
  reformulando: 'Reformulando la pregunta',
  clasificando: 'Clasificando la consulta',
  expandiendo: 'Ampliando los términos',
  recuperando: 'Buscando en el corpus',
  redactando: 'Redactando',
  verificando: 'Verificando las citas',
}

function Stage({
  path,
  current,
  progress,
}: {
  path: readonly StageName[]
  current: StageName | null
  progress: { done: number; total: number } | null
}) {
  const says = current ? SAYING[current] : 'Abriendo la consulta'
  const done = current ? path.indexOf(current) : path.length
  const step = Math.min(done + 1, path.length)

  return (
    <div
      role="status"
      aria-live="polite"
      aria-label={`${says}. Paso ${step} de ${path.length}.`}
      className="mb-4 inline-flex items-center gap-2.5 rounded-full border border-border bg-muted/50 px-4 py-2 text-[13px] font-medium text-muted-foreground shadow-sm"
    >
      <LoaderCircle className="h-3.5 w-3.5 shrink-0 animate-spin text-primary" />
      <span>
        {says}
        {progress && current === 'verificando' ? (
          <span className="tabular-nums">
            {' '}
            {progress.done}/{progress.total}
          </span>
        ) : null}
        …
      </span>
      <span aria-hidden="true" className="text-muted-foreground tabular-nums">
        {step} de {path.length}
      </span>
    </div>
  )
}

function Annotated({ caption, said }: { caption: string; said: string }) {
  return (
    <p className="mb-2 flex flex-wrap items-baseline gap-x-2 gap-y-1">
      <span className="inline-flex items-center rounded border border-primary/20 bg-primary/10 px-1.5 py-[2px] align-baseline text-[10px] font-semibold tracking-wider text-primary uppercase">
        {caption}
      </span>
      <span className="min-w-0 text-[14px] leading-relaxed text-foreground/80">{said}</span>
    </p>
  )
}

function UserAvatar({ who }: { who: Who | null }) {
  const [brokenPhoto, setBrokenPhoto] = useState(false)
  if (who && who.photo_url && !brokenPhoto) {
    return (
      <img
        src={who.photo_url}
        alt=""
        referrerPolicy="no-referrer"
        onError={() => setBrokenPhoto(true)}
        className="h-8 w-8 shrink-0 rounded-full border border-border object-cover shadow-sm"
      />
    )
  }
  if (who) {
    return (
      <span
        aria-hidden="true"
        className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-primary/20 bg-primary/10 text-[13px] font-semibold text-primary shadow-sm"
      >
        {initialOf(who)}
      </span>
    )
  }
  return (
    <span
      aria-hidden="true"
      className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-border bg-card text-muted-foreground shadow-sm"
    >
      <User className="h-4 w-4" />
    </span>
  )
}

interface Props {
  turn: TurnState
  rehydrated: boolean
  alive: boolean
  index: number
  who?: Who | null
  onRetry?: (() => void) | undefined
  onLiteral?: ((question: string) => void) | undefined
}

export function Turn({
  turn,
  rehydrated,
  alive,
  index,
  who = null,
  onRetry,
  onLiteral,
}: Props) {
  const [opened, setOpened] = useState(false)
  const [highlighted, setHighlighted] = useState<number | null>(null)

  const sawItFly = useRef(false)
  if (turn.phase === 'in_progress') sawItFly.current = true
  const isShowcase =
    sawItFly.current && index === 0 && !rehydrated &&
    turn.phase === 'settled' && turn.citations.length > 0
  useEffect(() => {
    if (isShowcase) setOpened(true)
  }, [isShowcase])

  useEffect(() => {
    if (turn.phase === 'in_progress') {
      setOpened(false)
      setHighlighted(null)
    }
  }, [turn.phase])

  const goToCitation = useCallback(
    (mark: number) => {
      setOpened(true)
      setHighlighted(mark)
      requestAnimationFrame(() =>
        document
          .getElementById(citationAnchor(index, mark))
          ?.scrollIntoView({ behavior: 'smooth', block: 'center' }),
      )
    },
    [index],
  )

  const inProgress = turn.phase === 'in_progress'

  const ordinals = useMemo(
    () => ordinalsOf(turn.text ?? '', turn.citations),
    [turn.text, turn.citations],
  )

  const cancelled = turn.error === CANCELLED_REASON

  const announcement =
    sawItFly.current && turn.phase === 'settled'
      ? turn.error
        ? cancelled
          ? 'Consulta cancelada.'
          : 'La consulta se cortó; el aviso está en pantalla.'
        : turn.repeal
          ? 'El artículo consultado está derogado; el detalle está en pantalla.'
          : turn.text !== null
            ? `Respuesta lista, con ${turn.citations.length} ${
                turn.citations.length === 1 ? 'cita verificada' : 'citas verificadas'
              }.`
            : 'No se pudo responder con citas comprobables; los artículos recuperados están en pantalla.'
      : ''

  const articles = turn.repeal ? [turn.repeal.article] : turn.articles

  const withoutText =
    turn.phase === 'settled' && !turn.repeal && !turn.error && turn.text === null

  if (!turn.question) return null

  return (
    <article>
      <div className="mb-6 flex w-full justify-end">
        <div className="flex max-w-[88%] flex-row-reverse gap-3 sm:gap-4">
          <UserAvatar who={who} />
          <div className="rounded-2xl rounded-tr-sm border border-border bg-muted px-5 py-3.5 text-[15px] leading-relaxed break-words whitespace-pre-wrap text-foreground shadow-sm">
            {turn.question}
          </div>
        </div>
      </div>

      <div className="mb-8">
        {turn.rewritten ? <Annotated caption="Entendí" said={turn.rewritten} /> : null}
        {onLiteral && turn.rewritten && turn.rewritten.trim() !== turn.question.trim() ? (
          <button
            type="button"
            className={cn(LINK_CLASS, 'mb-3')}
            onClick={() => onLiteral(turn.question)}
          >
            <Search className="h-3.5 w-3.5 shrink-0" />
            Buscar tal como lo escribí
          </button>
        ) : null}
        {turn.terms.length ? (
          <Annotated caption="Términos añadidos" said={turn.terms.join(' · ')} />
        ) : null}
        {turn.subquestions?.length ? (
          <Annotated caption="Se buscó también" said={turn.subquestions.join(' · ')} />
        ) : null}

        {inProgress ? (
          <Stage
            path={expectedPath(turn)}
            current={turn.stage}
            progress={turn.verification}
          />
        ) : null}

        <p role="status" className="sr-only">
          {announcement}
        </p>

        {turn.repeal ? <RepealedNotice notice={turn.repeal} /> : null}
        {turn.error ? (
          <ErrorNotice reason={turn.error} cancelled={cancelled} onRetry={onRetry} />
        ) : null}

        {withoutText ? (
          rehydrated ? (
            <SavedNoAnswerNote />
          ) : (
            <NoAnswerNotice failed={turn.failed} />
          )
        ) : null}

        {turn.text !== null ? (
          <>
            <Answer
              text={turn.text}
              citations={turn.citations}
              onGoToCitation={alive ? goToCitation : undefined}
              ordinals={ordinals}
            />
            <CopyAnswerButton
              text={turn.text}
              citations={turn.citations}
              ordinals={ordinals}
            />
          </>
        ) : null}

        {articles.length ? (
          <Articles
            articles={articles}
            citations={turn.citations}
            opened={opened}
            onOpen={setOpened}
            highlighted={highlighted}
            index={index}
            ordinals={ordinals}
          />
        ) : null}
      </div>
    </article>
  )
}

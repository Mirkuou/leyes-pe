import { useEffect, useRef } from 'react'
import { ArrowUp, FlaskConical, Square, Wallet } from 'lucide-react'
import { COVERAGE_LINE } from '../data/honesty'
import { cn } from '../ui/cn'

interface Props {
  draft: string
  onWrite: (text: string) => void
  onSend: () => void
  onCancel: () => void
  inProgress: boolean
  empty: boolean
  simulator: boolean
  noBalance: string | null
}

const MAX_HEIGHT = 200

export function Composer({
  draft,
  onWrite,
  onSend,
  onCancel,
  inProgress,
  empty,
  simulator,
  noBalance,
}: Props) {
  const field = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    const el = field.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT)}px`
  }, [draft])

  const blocked = noBalance !== null && !inProgress

  const canWrite = !inProgress && !blocked
  useEffect(() => {
    if (!canWrite) return
    if (!window.matchMedia('(hover: hover) and (pointer: fine)').matches) return
    field.current?.focus({ preventScroll: true })
  }, [canWrite])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return
      const active = document.activeElement
      if (
        active instanceof HTMLElement &&
        (active.tagName === 'TEXTAREA' ||
          active.tagName === 'INPUT' ||
          active.isContentEditable)
      )
        return
      e.preventDefault()
      field.current?.focus({ preventScroll: true })
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const keys = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing) return
    e.preventDefault()
    if (!inProgress && !blocked) onSend()
  }

  const lit = !blocked && (draft.trim().length > 0 || inProgress)

  return (
    <div className="relative mx-auto w-full max-w-3xl px-4">
      <form
        className="relative flex flex-col rounded-[26px] border border-border bg-card px-2 py-1.5 shadow-lg shadow-black/5 transition-all focus-within:border-ring focus-within:ring-[3px] focus-within:ring-ring/50 dark:shadow-black/30"
        onSubmit={(e) => {
          e.preventDefault()
          if (!inProgress && !blocked) onSend()
        }}
      >
        <textarea
          ref={field}
          rows={1}
          value={draft}
          onChange={(e) => onWrite(e.target.value)}
          onKeyDown={keys}
          className="max-h-[200px] w-full resize-none bg-transparent p-2 text-left align-top text-[15px] leading-normal break-words whitespace-pre-wrap text-foreground outline-none placeholder:text-muted-foreground disabled:opacity-70"
          placeholder={
            blocked
              ? noBalance
              : inProgress
                ? 'Esperando la respuesta: se verifica cita a cita antes de enseñarla'
                : empty
                  ? 'Cita un artículo, o nombra la figura jurídica'
                  : simulator
                    ?
                      'Sigue preguntando: aquí no se guarda nada'
                    : 'Sigue preguntando: la conversación se recuerda'
          }
          aria-label="Tu consulta sobre normativa peruana"
          aria-keyshortcuts="/"
          title="Atajo: la tecla / enfoca este campo desde cualquier sitio"
          disabled={inProgress || blocked}
        />

        <div className="flex items-center justify-end gap-2 px-1 pb-0.5">
          <button
            type={inProgress ? 'button' : 'submit'}
            aria-label={inProgress ? 'Cancelar la consulta' : 'Enviar la consulta'}
            title={inProgress ? 'Cancelar la consulta' : 'Enviar la consulta'}
            disabled={!lit}
            onClick={inProgress ? onCancel : undefined}
            className={cn(
              'inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full outline-none transition-all duration-200',
              'focus-visible:ring-[3px] focus-visible:ring-ring/50',
              'disabled:pointer-events-none',
              lit
                ? 'bg-accent text-accent-foreground shadow-sm hover:bg-accent/90'
                : 'bg-muted text-muted-foreground/60',
            )}
          >
            {inProgress ? (
              <Square className="h-3.5 w-3.5 fill-current" />
            ) : (
              <ArrowUp className="h-4 w-4" />
            )}
          </button>
        </div>
      </form>

      {simulator ? (
        <p className="mt-3 flex justify-center">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-dashed border-border bg-muted/60 px-2.5 py-1 text-[11.5px] leading-none font-medium text-muted-foreground">
            <FlaskConical aria-hidden="true" className="h-3.5 w-3.5" />
            Modo simulador · respuestas de guion, ni del corpus ni verificadas
          </span>
        </p>
      ) : null}

      {noBalance !== null ? (
        <div className="mt-3 flex justify-center">
          <div className="flex max-w-md items-start gap-2 rounded-xl border border-border bg-muted/40 px-3 py-2 text-[13px] leading-snug">
            <Wallet
              aria-hidden="true"
              className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground"
            />
            <p>
              {noBalance}{' '}
              <span className="text-muted-foreground">Escríbele al operador para recargar.</span>
            </p>
          </div>
        </div>
      ) : null}

      <p className="mt-3 text-center text-[11.5px] leading-snug text-muted-foreground">
        {COVERAGE_LINE}
      </p>
    </div>
  )
}

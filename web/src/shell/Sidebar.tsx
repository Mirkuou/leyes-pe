import { useRef, useState } from 'react'
import { Moon, MoreVertical, PanelLeft, Plus, Sun, Trash2, X } from 'lucide-react'
import type { Account, ConversationRow } from '../sse/contract'
import type { Who } from '../auth/session'
import type { Theme } from '../theme/theme'
import { Chip } from './Chip'
import { shortDate } from './date'
import { cn } from '../ui/cn'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '../ui/alert-dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '../ui/dropdown-menu'

function turnCount(n: number): string {
  return `${n} ${n === 1 ? 'turno' : 'turnos'}`
}

function whatIsCopied(row: ConversationRow): string {
  const result = row.label ? `«${row.label}»` : 'esta conversación'
  if (row.turns === 0) {
    return row.label
      ? `Se borra ${result}, aquí y en la base.`
      : 'Se borra esta conversación, que todavía no tiene ninguna pregunta, aquí y en la base.'
  }
  const count = row.turns === 1 ? 'con su turno' : `con sus ${row.turns} turnos`
  return `Se borra ${result} ${count}, aquí y en la base.`
}

export function ThemeButton({
  theme,
  onToggle,
  className,
}: {
  theme: Theme
  onToggle: () => void
  className?: string
}) {
  const toDark = theme === 'light'
  const says = toDark ? 'Cambiar a tema oscuro' : 'Cambiar a tema claro'
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-label={says}
      title={says}
      className={cn(
        'inline-flex h-9 items-center gap-2 rounded-lg px-2.5 text-sm text-muted-foreground transition-colors outline-none hover:bg-muted hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50',
        className,
      )}
    >
      {toDark ? <Moon className="h-4 w-4 shrink-0" /> : <Sun className="h-4 w-4 shrink-0" />}
      <span className="hidden sm:inline">{says}</span>
    </button>
  )
}

interface Props {
  rows: ConversationRow[] | null
  loading: boolean
  error: string | null
  opened: number | null
  canStart: boolean
  expanded: boolean
  collapsed: boolean
  onCollapse: () => void
  onClose: () => void
  onOpen: (id: number) => void
  onDelete: (id: number) => void
  onNew: () => void
  theme: Theme
  onToggleTheme: () => void
  who: Who | null
  account: Account | null
  readingAccount: boolean
  accountError: string | null
  onExpandAccount: () => void
}

export function Sidebar({
  rows,
  loading,
  error,
  opened,
  canStart,
  expanded,
  collapsed,
  onCollapse,
  onClose,
  onOpen,
  onDelete,
  onNew,
  theme,
  onToggleTheme,
  who,
  account,
  readingAccount,
  accountError,
  onExpandAccount,
}: Props) {
  const [target, setTarget] = useState<ConversationRow | null>(null)
  const [asking, setAsking] = useState(false)
  const wasDeleted = useRef(false)
  const newRef = useRef<HTMLButtonElement>(null)
  const sidebarRef = useRef<HTMLElement>(null)

  const returnFocus = (e: Event) => {
    e.preventDefault()
    if (wasDeleted.current) {
      wasDeleted.current = false
      focusFirstAvailable(newRef.current)
      return
    }
    const own = target
      ? sidebarRef.current?.querySelector<HTMLElement>(`[data-fila="${target.id}"]`)
      : null
    focusFirstAvailable(own, newRef.current)
  }

  function focusFirstAvailable(...candidates: (HTMLElement | null | undefined)[]) {
    for (const result of candidates) {
      if (!result || (result as HTMLButtonElement).disabled) continue
      result.focus()
      if (document.activeElement === result) return
    }
    sidebarRef.current?.focus()
  }

  const askDeletion = (row: ConversationRow) => {
    setTarget(row)
    setAsking(true)
  }

  return (
    <aside
      ref={sidebarRef}
      aria-label="Historial de conversaciones"
      tabIndex={-1}
      className={cn(
        'fixed inset-y-0 left-0 z-40 flex w-[272px] shrink-0 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground transition-transform duration-300 md:static md:translate-x-0',
        expanded ? 'translate-x-0' : '-translate-x-full',
        collapsed && 'md:hidden',
      )}
    >
      <div className="flex items-center justify-between gap-2 px-4 pt-4 pb-2">
        <span className="text-[15px] font-semibold tracking-tight">leyes-pe</span>
        <button
          type="button"
          onClick={onCollapse}
          aria-label="Plegar el historial"
          title="Plegar el historial"
          className="hidden h-8 w-8 items-center justify-center rounded-lg text-muted-foreground transition-colors outline-none hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50 md:inline-flex"
        >
          <PanelLeft className="h-4 w-4" />
        </button>
        <button
          type="button"
          onClick={onClose}
          aria-label="Cerrar el historial"
          className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-muted-foreground transition-colors outline-none hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50 md:hidden"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="px-3 pb-2">
        <button
          type="button"
          ref={newRef}
          disabled={!canStart}
          onClick={onNew}
          className="inline-flex h-9 w-full items-center gap-2 rounded-lg border border-sidebar-border bg-transparent px-3 text-sm font-medium transition-colors outline-none hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:pointer-events-none disabled:opacity-50"
        >
          <Plus className="h-4 w-4" />
          Nueva conversación
        </button>
      </div>

      <p className="px-4 pt-2 pb-1 text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">
        Conversaciones
      </p>

      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-2">
        {error ? (
          <p className="px-2 py-1.5 text-xs leading-relaxed text-destructive">
            No se pudo leer el historial. {error}
          </p>
        ) : null}

        {rows === null ? (
          loading ? (
            <p className="px-2 py-1.5 text-xs text-muted-foreground">Leyendo…</p>
          ) : null
        ) : rows.length === 0 ? (
          <p className="px-2 py-1.5 text-xs leading-relaxed text-muted-foreground">
            Todavía no hay ninguna conversación guardada. La primera pregunta abre una.
          </p>
        ) : (
          <ul className="flex flex-col gap-0.5">
            {rows.map((row) => {
              const isCurrent = row.id === opened
              const name = row.label ?? `del ${shortDate(row.created_at)}`
              return (
                <li
                  key={row.id}
                  className={cn(
                    'group relative rounded-lg transition-colors',
                    isCurrent ? 'bg-sidebar-accent' : 'hover:bg-sidebar-accent/60',
                  )}
                >
                  <button
                    type="button"
                    aria-current={isCurrent ? 'true' : undefined}
                    onClick={() => onOpen(row.id)}
                    className="flex w-full min-w-0 flex-col gap-0.5 rounded-lg py-2 pr-9 pl-2.5 text-left outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
                  >
                    <span className="flex min-w-0 items-center gap-1.5">
                      {isCurrent ? (
                        <span
                          aria-hidden="true"
                          className="h-1.5 w-1.5 shrink-0 rounded-full bg-sidebar-primary"
                        />
                      ) : null}
                      <span className="min-w-0 truncate text-[13px] leading-snug">
                        {row.label ?? (
                          <em className="text-muted-foreground">sin preguntas aún</em>
                        )}
                      </span>
                    </span>
                    <span className="text-[11px] text-muted-foreground tabular-nums">
                      {shortDate(row.created_at)} · {turnCount(row.turns)}
                    </span>
                  </button>

                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <button
                        type="button"
                        data-fila={row.id}
                        aria-label={`Acciones de la conversación ${name}`}
                        className="absolute top-1/2 right-1 inline-flex h-7 w-7 -translate-y-1/2 items-center justify-center rounded-md text-muted-foreground transition-colors outline-none hover:bg-muted hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50 md:opacity-0 md:group-focus-within:opacity-100 md:group-hover:opacity-100 md:data-[state=open]:opacity-100"
                      >
                        <MoreVertical className="h-4 w-4" />
                      </button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end" className="w-40">
                      <DropdownMenuItem
                        variant="destructive"
                        onSelect={() => askDeletion(row)}
                      >
                        <Trash2 />
                        Borrar
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                </li>
              )
            })}
          </ul>
        )}
      </div>

      <div className="flex flex-col gap-1 border-t border-sidebar-border px-3 py-3">
        <ThemeButton theme={theme} onToggle={onToggleTheme} className="w-full" />
        {who ? (
          <Chip
            who={who}
            account={account}
            readingAccount={readingAccount}
            accountError={accountError}
            onExpandAccount={onExpandAccount}
          />
        ) : null}
      </div>

      <AlertDialog open={asking} onOpenChange={setAsking}>
        <AlertDialogContent onCloseAutoFocus={returnFocus}>
          <AlertDialogHeader>
            <AlertDialogTitle>¿Borrar esta conversación?</AlertDialogTitle>
            <AlertDialogDescription>
              {target ? whatIsCopied(target) : 'Se borra esta conversación.'} No hay
              papelera: esto no se puede deshacer.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancelar</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                wasDeleted.current = true
                if (target) onDelete(target.id)
              }}
            >
              Borrar la conversación
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </aside>
  )
}

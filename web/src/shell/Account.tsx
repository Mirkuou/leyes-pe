import { useState } from 'react'
import { ChevronRight } from 'lucide-react'
import type { Account, QueryMode, AccountTransaction } from '../sse/contract'
import { shortDate } from './date'
import { cn } from '../ui/cn'

const KIND_LABEL: Record<AccountTransaction['kind'], string> = {
  cargo: 'Consulta',
  deposito: 'Depósito',
}

const MODE_LABEL: Record<QueryMode, string> = {
  exacta: 'Cita exacta',
  tecnica: 'Término técnico',
  natural: 'Lenguaje corriente',
}

interface Props {
  account: Account | null
  reading: boolean
  error: string | null
  onExpand: () => void
}

export function AccountPanel({ account, reading, error, onExpand }: Props) {
  const [isOpen, setIsOpen] = useState(false)

  const said = account ? account.balance_text : reading ? 'leyendo…' : 'sin leer'

  return (
    <details
      open={isOpen}
      onToggle={(e) => {
        const now = (e.currentTarget as HTMLDetailsElement).open
        setIsOpen(now)
        if (now) onExpand()
      }}
      className="mt-1 overflow-hidden rounded-lg border border-sidebar-border"
    >
      <summary className="flex cursor-pointer list-none items-center gap-2 px-2 py-1.5 text-[13px] transition-colors outline-none hover:bg-sidebar-accent focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:ring-inset [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden="true"
          className={cn(
            'h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform duration-200',
            isOpen && 'rotate-90',
          )}
        />
        <span className="text-muted-foreground">Saldo</span>
        <span
          title={account === null && error !== null ? error : undefined}
          className={cn(
            'ml-auto truncate font-medium text-sidebar-foreground',
            account && 'tabular-nums',
          )}
        >
          {said}
        </span>
      </summary>

      <div className="max-h-[40vh] overflow-y-auto border-t border-sidebar-border px-2 py-2">
        {error ? (
          <p className="px-1 pb-1.5 text-xs leading-relaxed text-destructive">
            No se pudo leer la cuenta. {error}
          </p>
        ) : null}

        <p className="px-1 pb-1 text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">
          Últimos movimientos
        </p>

        {account === null ? (
          reading ? (
            <p className="px-1 py-1 text-xs text-muted-foreground">Leyendo…</p>
          ) : null
        ) : account.transactions.length === 0 ? (
          <p className="px-1 py-1 text-xs leading-relaxed text-muted-foreground">
            Sin movimientos todavía.
          </p>
        ) : (
          <ul className="flex flex-col">
            {account.transactions.map((transaction, i) => (
              <LedgerEntry key={i} transaction={transaction} />
            ))}
          </ul>
        )}
      </div>
    </details>
  )
}

function LedgerEntry({ transaction }: { transaction: AccountTransaction }) {
  const { query } = transaction

  const header = (
    <>
      <span className="text-sidebar-foreground">{KIND_LABEL[transaction.kind]}</span>
      <span className="ml-auto shrink-0 tabular-nums text-sidebar-foreground">
        {transaction.amount_text}
      </span>
    </>
  )
  const date = (
    <span className="text-[11px] tabular-nums text-muted-foreground">
      {shortDate(transaction.created_at)}
    </span>
  )

  if (query === null) {
    return (
      <li className="flex flex-col gap-0.5 rounded-md px-2 py-1.5 pl-[26px] text-[13px]">
        <span className="flex items-center gap-2">{header}</span>
        {date}
      </li>
    )
  }

  return (
    <li>
      <details className="group rounded-md">
        <summary className="flex cursor-pointer list-none flex-col gap-0.5 rounded-md px-2 py-1.5 text-[13px] transition-colors outline-none hover:bg-sidebar-accent focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:ring-inset [&::-webkit-details-marker]:hidden">
          <span className="flex items-center gap-2">
            <ChevronRight
              aria-hidden="true"
              className="h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform duration-200 group-open:rotate-90"
            />
            {header}
          </span>
          <span className="pl-[22px]">{date}</span>
        </summary>

        <dl className="grid grid-cols-[1fr_auto] gap-x-3 gap-y-0.5 px-2 pt-0.5 pb-2 pl-[26px] text-[11px]">
          <dt className="text-muted-foreground">Modo</dt>
          <dd className="text-right text-sidebar-foreground">{MODE_LABEL[query.mode]}</dd>
          <dt className="text-muted-foreground">Tokens de entrada</dt>
          <dd className="text-right tabular-nums text-sidebar-foreground">
            {query.input_tokens}
          </dd>
          <dt className="text-muted-foreground">Tokens de salida</dt>
          <dd className="text-right tabular-nums text-sidebar-foreground">
            {query.output_tokens}
          </dd>
        </dl>
      </details>
    </li>
  )
}

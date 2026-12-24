import { useState } from 'react'
import { LogOut } from 'lucide-react'
import type { Account } from '../sse/contract'
import type { Who } from '../auth/session'
import { signOut } from '../auth/session'
import { AccountPanel } from './Account'

export function initialOf(who: Who): string {
  const source = who.name.trim() || who.email.trim()
  return (Array.from(source)[0] ?? '?').toUpperCase()
}

interface Props {
  who: Who
  account: Account | null
  readingAccount: boolean
  accountError: string | null
  onExpandAccount: () => void
}

export function Chip({ who, account, readingAccount, accountError, onExpandAccount }: Props) {
  const [brokenPhoto, setBrokenPhoto] = useState(false)
  const [signingOut, setSigningOut] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const onSignOut = async () => {
    setSigningOut(true)
    setError(null)
    try {
      await signOut()
      window.location.replace('/')
    } catch {
      setError('No se pudo salir. La sesión sigue abierta.')
      setSigningOut(false)
    }
  }

  return (
    <div>
      <div className="flex items-center gap-2.5 px-1 py-1">
        {who.photo_url && !brokenPhoto ? (
          <img
            src={who.photo_url}
            alt=""
            referrerPolicy="no-referrer"
            onError={() => setBrokenPhoto(true)}
            className="h-8 w-8 shrink-0 rounded-full border border-sidebar-border object-cover"
          />
        ) : (
          <span
            aria-hidden="true"
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-primary/20 bg-primary/10 text-[13px] font-semibold text-primary"
          >
            {initialOf(who)}
          </span>
        )}

        <div className="min-w-0 flex-1">
          <p className="truncate text-[13px] leading-tight font-medium text-sidebar-foreground">
            {who.name}
          </p>
          <p
            title={who.email}
            className="truncate text-[11px] leading-tight text-muted-foreground"
          >
            {who.email}
          </p>
        </div>

        <button
          type="button"
          onClick={() => void onSignOut()}
          disabled={signingOut}
          aria-label="Salir"
          title="Salir"
          className="inline-flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-lg text-muted-foreground transition-colors outline-none hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:pointer-events-none disabled:opacity-50"
        >
          <LogOut className="h-4 w-4" />
        </button>
      </div>

      {error ? (
        <p role="alert" className="px-1 pt-1 text-[11px] leading-snug text-destructive">
          {error}
        </p>
      ) : null}

      <AccountPanel
        account={account}
        reading={readingAccount}
        error={accountError}
        onExpand={onExpandAccount}
      />
    </div>
  )
}

import { useEffect, useState } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { CircleAlert, Clock, KeyRound, RotateCcw, ServerOff } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import type { Entry } from './session'
import { SIGN_IN_PATH, checkEntry } from './session'
import { ThemeButton } from '../shell/Sidebar'
import type { Theme } from '../theme/theme'
import { COVERAGE_LINE, VERIFIED_PROMISE } from '../data/honesty'
import { cn } from '../ui/cn'

const CURVE: [number, number, number, number] = [0.22, 1, 0.36, 1]

export type Notice =
  | { category: 'none' }
  | { category: 'sign_in_failed' }
  | { category: 'session_expired'; cutAnAnswer: boolean }

function CitationMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" aria-hidden="true" className={className}>
      <path
        d="M12 8H8v16h4M20 8h4v16h-4"
        fill="none"
        stroke="currentColor"
        strokeWidth="2.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path d="M15 22V10h2v12z" fill="currentColor" />
    </svg>
  )
}

function Letterhead() {
  return (
    <div className="flex items-center gap-3">
      <span className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-accent-foreground text-accent shadow-sm">
        <CitationMark className="h-6 w-6" />
      </span>
      <span className="text-[18px] leading-none font-semibold tracking-tight text-foreground">
        leyes-pe
      </span>
    </div>
  )
}

function Note({
  Icon,
  title,
  children,
}: {
  Icon: LucideIcon
  title: string
  children: React.ReactNode
}) {
  return (
    <section
      role="status"
      className="mt-6 rounded-xl border border-border bg-card p-4 shadow-sm sm:p-5"
    >
      <header className="mb-1.5 flex items-start gap-2.5">
        <Icon
          aria-hidden="true"
          className="mt-px h-[18px] w-[18px] shrink-0 text-muted-foreground"
        />
        <h2 className="text-[14px] leading-snug font-semibold text-foreground">{title}</h2>
      </header>
      <div className="space-y-2 text-[14px] leading-relaxed text-foreground/85">{children}</div>
    </section>
  )
}

function GoogleLogo({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" className={className}>
      <path
        fill="#4285F4"
        d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z"
      />
      <path
        fill="#34A853"
        d="M12 23c2.97 0 5.46-.98 7.28-2.65l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84A11 11 0 0 0 12 23z"
      />
      <path fill="#FBBC05" d="M5.84 14.11a6.6 6.6 0 0 1 0-4.22V7.05H2.18a11 11 0 0 0 0 9.9l3.66-2.84z" />
      <path
        fill="#EA4335"
        d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.05l3.66 2.84c.87-2.6 3.3-4.51 6.16-4.51z"
      />
    </svg>
  )
}

function Frame({
  theme,
  onToggleTheme,
  children,
}: {
  theme: Theme
  onToggleTheme: () => void
  children: React.ReactNode
}) {
  const reducedMotion = useReducedMotion()
  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-background text-foreground">
      <main className="flex min-h-0 flex-1 flex-col overflow-y-auto px-5">
        <motion.div
          initial={{ opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: reducedMotion ? 0 : 0.35, ease: CURVE }}
          className="mx-auto my-auto w-full max-w-[28rem] py-10"
        >
          <div className="mb-8 flex items-center justify-between gap-3">
            <Letterhead />
            <ThemeButton theme={theme} onToggle={onToggleTheme} className="-mr-2.5" />
          </div>
          {children}
        </motion.div>
      </main>
    </div>
  )
}

export function SignInGate({
  notice,
  theme,
  onToggleTheme,
}: {
  notice: Notice
  theme: Theme
  onToggleTheme: () => void
}) {
  const [entry, setEntry] = useState<Entry | null>(null)
  const [going, setGoing] = useState(false)

  const check = async (): Promise<Entry> => {
    setGoing(true)
    const result = await checkEntry()
    setEntry(result)
    setGoing(false)
    return result
  }

  const signIn = async () => {
    const result = await check()
    if (result.status === 'ready') {
      setGoing(true)
      window.location.assign(SIGN_IN_PATH)
    }
  }

  const noCredentials = entry?.status === 'no_credentials'

  return (
    <Frame theme={theme} onToggleTheme={onToggleTheme}>
      <h1 className="text-[28px] leading-tight font-semibold tracking-tight text-balance text-foreground">
        Normativa peruana, citada artículo por artículo.
      </h1>
      <p className="mt-3 text-[14px] leading-relaxed text-muted-foreground">
        {VERIFIED_PROMISE}
      </p>

      {notice.category === 'sign_in_failed' ? (
        <Note Icon={CircleAlert} title="No se pudo completar el acceso.">
          <p>
            Inténtalo otra vez. Si vuelve a pasar, cierra la pestaña de Google y empieza de
            nuevo desde aquí.
          </p>
        </Note>
      ) : null}

      {notice.category === 'session_expired' ? (
        <Note Icon={Clock} title="Tu sesión caducó.">
          <p>
            Vuelve a entrar con la misma cuenta: tus conversaciones guardadas siguen donde
            estaban.
          </p>
          {notice.cutAnAnswer ? (
            <p>
              La respuesta que estaba en curso se cortó y no llegó a guardarse. Habrá que
              volver a preguntarla.
            </p>
          ) : null}
        </Note>
      ) : null}

      {entry?.status === 'no_credentials' ? (
        <Note Icon={KeyRound} title="Falta configurar el acceso.">
          <p>{entry.message}</p>
          <p>
            Las credenciales se leen al arrancar, así que después de pegarlas hay que reiniciar
            el servidor.
          </p>
          <div className="pt-1">
            <button
              type="button"
              onClick={() => void check()}
              disabled={going}
              className="inline-flex h-9 cursor-pointer items-center gap-2 rounded-lg border border-border bg-card px-3 text-[13px] font-medium text-foreground transition-colors outline-none hover:bg-muted focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:pointer-events-none disabled:opacity-55"
            >
              <RotateCcw className="h-4 w-4" />
              {going ? 'Comprobando…' : 'Volver a comprobar'}
            </button>
          </div>
        </Note>
      ) : null}

      {entry?.status === 'unreachable' ? (
        <Note Icon={ServerOff} title="No se pudo hablar con el servidor.">
          <p>{entry.detail} Vuelve a intentarlo cuando esté en pie.</p>
        </Note>
      ) : null}

      <button
        type="button"
        onClick={() => void signIn()}
        disabled={noCredentials || going}
        title={
          noCredentials
            ? 'El acceso con Google todavía no está configurado en este servidor.'
            : undefined
        }
        className={cn(
          'mt-7 inline-flex h-11 w-full cursor-pointer items-center justify-center gap-3 rounded-lg border border-border bg-card px-4 text-[14px] font-medium text-foreground shadow-sm transition-colors outline-none',
          'hover:bg-muted focus-visible:ring-[3px] focus-visible:ring-ring/50',
          'disabled:pointer-events-none disabled:opacity-55',
        )}
      >
        <GoogleLogo className="h-[18px] w-[18px] shrink-0" />
        {going ? 'Comprobando el acceso…' : 'Continuar con Google'}
      </button>

      <p className="mt-3 text-[12px] leading-relaxed text-muted-foreground">
        Google solo confirma quién eres —nombre, correo y foto—. No se guarda ningún permiso
        sobre tu cuenta.
      </p>

      <p className="mt-6 border-t border-border pt-4 text-[11.5px] leading-snug text-muted-foreground">
        {COVERAGE_LINE}
      </p>
    </Frame>
  )
}

export function NoServer({
  detail,
  onRetryRequest,
  theme,
  onToggleTheme,
}: {
  detail: string
  onRetryRequest: () => void
  theme: Theme
  onToggleTheme: () => void
}) {
  return (
    <Frame theme={theme} onToggleTheme={onToggleTheme}>
      <h1 className="text-[18px] leading-snug font-semibold tracking-tight text-foreground">
        No se pudo hablar con el servidor.
      </h1>
      <div className="mt-3 space-y-2 text-[14px] leading-relaxed text-muted-foreground">
        <p>
          Esto no significa que no tengas sesión: significa que no se ha podido preguntar. El
          servidor puede estar apagado, arrancando —tarda unos segundos en cargar el modelo— o
          reiniciándose.
        </p>
        <p>{detail}</p>
      </div>

      <button
        type="button"
        onClick={onRetryRequest}
        className="mt-6 inline-flex h-11 cursor-pointer items-center gap-2 rounded-lg border border-border bg-card px-4 text-[14px] font-medium text-foreground shadow-sm transition-colors outline-none hover:bg-muted focus-visible:ring-[3px] focus-visible:ring-ring/50"
      >
        <RotateCcw className="h-4 w-4" />
        Volver a intentarlo
      </button>
    </Frame>
  )
}

export function Checking({ theme, onToggleTheme }: { theme: Theme; onToggleTheme: () => void }) {
  const [isVisible, setIsVisible] = useState(false)
  useEffect(() => {
    const t = setTimeout(() => setIsVisible(true), 400)
    return () => clearTimeout(t)
  }, [])
  return (
    <Frame theme={theme} onToggleTheme={onToggleTheme}>
      <p
        className={cn(
          'text-[14px] leading-relaxed text-muted-foreground transition-opacity duration-200',
          isVisible ? 'opacity-100' : 'opacity-0',
        )}
      >
        Comprobando la sesión…
      </p>
    </Frame>
  )
}

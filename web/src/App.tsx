import { useEffect, useRef, useState, useReducer } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { PanelLeft, Plus } from 'lucide-react'
import type { Account, ConversationRow, SavedTurn } from './sse/contract'
import {
  NoBalance,
  deleteConversation,
  ask,
  readConversation,
  readAccount,
  listConversations,
  usesRealApi,
} from './sse/source'
import type { Who } from './auth/session'
import { SessionExpired, ServerUnreachable, signInFailed, readMe } from './auth/session'
import type { Notice } from './auth/SignInGate'
import { Checking, SignInGate, NoServer } from './auth/SignInGate'
import { Sidebar, ThemeButton } from './shell/Sidebar'
import { Examples, Greeting } from './chat/Cover'
import { Turn } from './chat/Turn'
import { Composer } from './chat/Composer'
import { useTheme } from './theme/theme'
import { cn } from './ui/cn'
import type { TurnState } from './turn/state'
import { reduce, EMPTY_TURN } from './turn/state'

const CURVE: [number, number, number, number] = [0.22, 1, 0.36, 1]

interface ThreadTurn {
  turn: TurnState
  rehydrated: boolean
}

type Gatekeeper =
  | { phase: 'no_gatekeeper' }
  | { phase: 'checking' }
  | { phase: 'inside'; who: Who }
  | { phase: 'outside'; notice: Notice }
  | { phase: 'unreachable'; detail: string }

function rehydrate(row: SavedTurn): ThreadTurn {
  return {
    rehydrated: true,
    turn: {
      ...EMPTY_TURN,
      phase: 'settled',
      question: row.question,
      rewritten: row.rewritten_question ?? undefined,
      text: row.answer,
      citations: row.citations ?? [],
      articles: row.retrieved_articles ?? [],
    },
  }
}

export default function App() {
  const [turn, dispatch] = useReducer(reduce, EMPTY_TURN)
  const [previous, setPrevious] = useState<ThreadTurn[]>([])
  const [conversationId, setConversationId] = useState<number | null>(null)
  const [draft, setDraft] = useState('')
  const [rows, setRows] = useState<ConversationRow[] | null>(null)
  const [readingRows, setReadingRows] = useState(false)
  const [historyError, setHistoryError] = useState<string | null>(null)
  const [account, setAccount] = useState<Account | null>(null)
  const [readingAccount, setReadingAccount] = useState(false)
  const [accountError, setAccountError] = useState<string | null>(null)
  const [noBalance, setNoBalance] = useState<string | null>(null)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => {
    try {
      return localStorage.getItem('leyes_pe_sidebar') === 'collapsed'
    } catch {
      return false
    }
  })
  const toggleSidebar = () =>
    setSidebarCollapsed((v) => {
      const next = !v
      try {
        localStorage.setItem('leyes_pe_sidebar', next ? 'collapsed' : 'expanded')
      } catch {
      }
      return next
    })
  const [gatekeeper, setGatekeeper] = useState<Gatekeeper>(() =>
    usesRealApi() ? { phase: 'checking' } : { phase: 'no_gatekeeper' },
  )
  const [attempt, setAttempt] = useState(0)
  const abortRef = useRef<AbortController | null>(null)
  const literalRef = useRef(false)
  const endRef = useRef<HTMLDivElement | null>(null)

  const { theme, toggle: toggleTheme } = useTheme()
  const reducedMotion = useReducedMotion()
  const lasts = (seconds: number) => (reducedMotion ? 0 : seconds)

  const withApi = usesRealApi()

  useEffect(() => () => abortRef.current?.abort(), [])

  useEffect(() => {
    if (!withApi) return
    let mounted = true
    void (async () => {
      try {
        const who = await readMe()
        if (!mounted) return
        setGatekeeper(
          who
            ? { phase: 'inside', who }
            : {
                phase: 'outside',
                notice: signInFailed() ? { category: 'sign_in_failed' } : { category: 'none' },
              },
        )
      } catch (err) {
        if (!mounted) return
        setGatekeeper({
          phase: 'unreachable',
          detail:
            err instanceof ServerUnreachable
              ? err.message
              : 'No se pudo leer la respuesta del servidor.',
        })
      }
    })()
    return () => {
      mounted = false
    }
  }, [withApi, attempt])

  useEffect(() => {
    if (withApi && gatekeeper.phase === 'inside') void loadHistory()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [withApi, gatekeeper.phase])

  useEffect(() => {
    if (withApi && gatekeeper.phase === 'inside') void loadAccount()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [withApi, gatekeeper.phase])

  useEffect(() => {
    if (turn.phase !== 'in_progress') return
    endRef.current?.scrollIntoView({ block: 'end' })
  }, [turn.phase])

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: 'end' })
  }, [previous.length, conversationId])

  const ifSessionExpired = (err: unknown, cutAnAnswer: boolean): boolean => {
    if (!(err instanceof SessionExpired)) return false
    abortRef.current?.abort()
    setGatekeeper({ phase: 'outside', notice: { category: 'session_expired', cutAnAnswer } })
    return true
  }

  const submit = async (question: string, retrying = false, literal = false) => {
    const trimmed = question.trim()
    if (!trimmed) return
    literalRef.current = literal
    abortRef.current?.abort()
    const control = new AbortController()
    abortRef.current = control
    setDraft('')
    setDrawerOpen(false)
    if (!retrying && turn.phase === 'settled') {
      setPrevious((p) => [...p, { turn, rehydrated: false }])
    }
    dispatch({ kind: 'start', question: trimmed })
    try {
      for await (const event of ask(
        trimmed,
        control.signal,
        conversationId ?? undefined,
        setConversationId,
        literal,
      )) {
        if (control.signal.aborted) return
        dispatch({ kind: 'event', event })
      }
    } catch (err) {
      if ((err as Error)?.name === 'AbortError') return
      if (ifSessionExpired(err, true)) return
      if (err instanceof NoBalance) {
        dispatch({ kind: 'reset' })
        setDraft(trimmed)
        setNoBalance(err.message)
        if (withApi) void loadAccount()
        return
      }
      dispatch({
        kind: 'event',
        event: { event: 'error', reason: (err as Error).message },
      })
    }
    if (withApi && !control.signal.aborted) {
      void loadHistory()
      void loadAccount()
    }
  }

  const newConversation = () => {
    abortRef.current?.abort()
    setPrevious([])
    setConversationId(null)
    setDraft('')
    setDrawerOpen(false)
    dispatch({ kind: 'reset' })
  }

  const loadAccount = async () => {
    setReadingAccount(true)
    setAccountError(null)
    try {
      const readValue = await readAccount()
      setAccount(readValue)
      if (readValue.balance_micros > 0) setNoBalance(null)
    } catch (err) {
      if (ifSessionExpired(err, inProgress)) return
      setAccountError((err as Error).message)
    } finally {
      setReadingAccount(false)
    }
  }

  const loadHistory = async () => {
    setReadingRows(true)
    setHistoryError(null)
    try {
      setRows(await listConversations())
    } catch (err) {
      if (ifSessionExpired(err, inProgress)) return
      setHistoryError((err as Error).message)
    } finally {
      setReadingRows(false)
    }
  }

  const openSaved = async (id: number) => {
    abortRef.current?.abort()
    try {
      const saved = await readConversation(id)
      setPrevious(saved.turns.map(rehydrate))
      setConversationId(saved.id)
      setDraft('')
      setDrawerOpen(false)
      dispatch({ kind: 'reset' })
    } catch (err) {
      if (ifSessionExpired(err, inProgress)) return
      setHistoryError((err as Error).message)
    }
  }

  const deleteSaved = async (id: number) => {
    setHistoryError(null)
    try {
      await deleteConversation(id)
      if (id === conversationId) newConversation()
      await loadHistory()
    } catch (err) {
      if (ifSessionExpired(err, inProgress)) return
      setHistoryError((err as Error).message)
    }
  }

  const cancel = () => {
    abortRef.current?.abort()
    dispatch({ kind: 'cancel' })
  }

  const retry = () => void submit(turn.question, true, literalRef.current)

  const searchLiteral = (question: string) => void submit(question, false, true)

  const inProgress = turn.phase === 'in_progress'
  const threadEmpty = previous.length === 0 && turn.phase === 'idle'

  if (gatekeeper.phase === 'checking') {
    return <Checking theme={theme} onToggleTheme={toggleTheme} />
  }
  if (gatekeeper.phase === 'outside') {
    return <SignInGate notice={gatekeeper.notice} theme={theme} onToggleTheme={toggleTheme} />
  }
  if (gatekeeper.phase === 'unreachable') {
    return (
      <NoServer
        detail={gatekeeper.detail}
        onRetryRequest={() => {
          setGatekeeper({ phase: 'checking' })
          setAttempt((n) => n + 1)
        }}
        theme={theme}
        onToggleTheme={toggleTheme}
      />
    )
  }

  const who = gatekeeper.phase === 'inside' ? gatekeeper.who : null

  return (
    <div className="flex h-dvh overflow-hidden bg-background text-foreground">
      {withApi ? (
        <Sidebar
          who={who}
          collapsed={sidebarCollapsed}
          onCollapse={toggleSidebar}
          account={account}
          readingAccount={readingAccount}
          accountError={accountError}
          onExpandAccount={() => void loadAccount()}
          rows={rows}
          loading={readingRows}
          error={historyError}
          opened={conversationId}
          canStart={!threadEmpty}
          expanded={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          onOpen={(id) => void openSaved(id)}
          onDelete={(id) => void deleteSaved(id)}
          onNew={newConversation}
          theme={theme}
          onToggleTheme={toggleTheme}
        />
      ) : null}

      {withApi && drawerOpen ? (
        <button
          type="button"
          aria-label="Cerrar el historial"
          onClick={() => setDrawerOpen(false)}
          className="fixed inset-0 z-30 bg-black/50 md:hidden"
        />
      ) : null}

      <div className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background">
        <header
          className={cn(
            'flex h-12 shrink-0 items-center gap-1 px-3',
            withApi && !sidebarCollapsed && 'md:hidden',
          )}
        >
          {withApi ? (
            <button
              type="button"
              aria-label="Abrir el historial"
              aria-expanded={drawerOpen || undefined}
              title="Abrir el historial"
              onClick={() =>
                window.matchMedia('(min-width: 768px)').matches
                  ? toggleSidebar()
                  : setDrawerOpen((v) => !v)
              }
              className="inline-flex h-9 w-9 items-center justify-center rounded-lg text-muted-foreground transition-colors outline-none hover:bg-muted hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50"
            >
              <PanelLeft className="h-4 w-4" />
            </button>
          ) : null}
          <span className="text-[15px] font-semibold tracking-tight">leyes-pe</span>
          <span className="flex-1" />
          {withApi && sidebarCollapsed && account ? (
            <span
              title="El saldo de tu cuenta · se administra en el historial"
              className="hidden px-1 text-[13px] font-medium text-muted-foreground tabular-nums md:inline"
            >
              {account.balance_text}
            </span>
          ) : null}
          {!withApi || sidebarCollapsed ? (
            <>
              <button
                type="button"
                disabled={threadEmpty}
                onClick={newConversation}
                aria-label="Nueva conversación"
                title="Nueva conversación"
                className={cn(
                  'inline-flex h-9 items-center gap-2 rounded-lg border border-border px-3 text-sm font-medium transition-colors outline-none hover:bg-muted focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:pointer-events-none disabled:opacity-50',
                  withApi && 'hidden md:inline-flex',
                )}
              >
                <Plus className="h-4 w-4" />
                <span className="hidden sm:inline">Nueva conversación</span>
              </button>
              <ThemeButton
                theme={theme}
                onToggle={toggleTheme}
                className={cn(withApi && 'hidden md:inline-flex')}
              />
            </>
          ) : null}
        </header>

        {!threadEmpty ? (
          <div className="min-h-0 flex-1 overflow-y-auto p-4 md:px-8 md:pt-6">
            <div className="mx-auto flex max-w-3xl flex-col pb-6">
              {previous.map((p, i) => (
                <Turn
                  key={`${conversationId ?? 'new'}:${i}`}
                  turn={p.turn}
                  rehydrated={p.rehydrated}
                  alive
                  index={i}
                  who={who}
                  onLiteral={
                    turn.phase === 'idle' && i === previous.length - 1 && noBalance === null
                      ? searchLiteral
                      : undefined
                  }
                />
              ))}
              <Turn
                turn={turn}
                rehydrated={false}
                alive
                index={previous.length}
                who={who}
                onRetry={retry}
                onLiteral={noBalance === null ? searchLiteral : undefined}
              />
              <div ref={endRef} />
            </div>
          </div>
        ) : null}

        <AnimatePresence>
          {threadEmpty ? (
            <motion.div
              key="saludo"
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -10 }}
              transition={{ duration: lasts(0.35), ease: CURVE }}
              className="flex min-h-0 flex-auto flex-col overflow-y-auto px-4 pb-8"
            >
              <div className="mt-auto w-full">
                <Greeting />
              </div>
            </motion.div>
          ) : null}
        </AnimatePresence>

        <motion.div
          layout="position"
          transition={{ duration: lasts(0.55), ease: CURVE }}
          className={cn(
            'w-full shrink-0',
            !threadEmpty &&
              'bg-linear-to-t from-background via-background/90 to-transparent pt-12 pb-3',
          )}
        >
          <Composer
            draft={draft}
            onWrite={setDraft}
            onSend={() => void submit(draft)}
            onCancel={cancel}
            inProgress={inProgress}
            empty={threadEmpty}
            simulator={!withApi}
            noBalance={noBalance}
          />
        </motion.div>

        <AnimatePresence>
          {threadEmpty ? (
            <motion.div
              key="ejemplos"
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0 }}
              transition={{ duration: lasts(0.35), ease: CURVE, delay: lasts(0.05) }}
              className="mt-5 w-full shrink-0"
            >
              <Examples onChoose={(t) => void submit(t)} />
            </motion.div>
          ) : null}
        </AnimatePresence>

        {threadEmpty ? <div className="min-h-0 flex-1" aria-hidden /> : null}
      </div>
    </div>
  )
}

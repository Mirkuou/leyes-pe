import type { Account, SavedConversation, StreamEvent, ConversationRow } from './contract'
import { SessionExpired } from '../auth/session'
import { simulate } from './simulator'

export class NoBalance extends Error {
  constructor(reason: string) {
    super(reason)
    this.name = 'NoBalance'
  }
}

const FALLBACK_NO_BALANCE = 'Tu saldo no alcanza para seguir consultando.'

export const usesRealApi = (): boolean =>
  new URLSearchParams(window.location.search).get('sim') !== '1'

async function* readSse(body: ReadableStream<Uint8Array>): AsyncGenerator<StreamEvent> {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let rest = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    rest += decoder.decode(value, { stream: true })
    const blocks = rest.split('\n\n')
    rest = blocks.pop() ?? ''
    for (const block of blocks) {
      let name = ''
      let data = ''
      for (const line of block.split('\n')) {
        if (line.startsWith('event:')) name = line.slice(6).trim()
        else if (line.startsWith('data:')) data += line.slice(5).trim()
      }
      if (!name || !data) continue
      yield { event: name, ...JSON.parse(data) } as StreamEvent
    }
  }
}

async function openConversation(signal: AbortSignal): Promise<number> {
  const answer = await fetch('/conversations', { method: 'POST', signal: signal })
  if (answer.status === 401) throw new SessionExpired()
  if (!answer.ok) throw new Error(`La API respondió ${answer.status}.`)
  return (await answer.json()).id as number
}

export async function listConversations(): Promise<ConversationRow[]> {
  const answer = await fetch('/conversations')
  if (answer.status === 401) throw new SessionExpired()
  if (!answer.ok) throw new Error(`La API respondió ${answer.status}.`)
  return (await answer.json()) as ConversationRow[]
}

export async function readConversation(id: number): Promise<SavedConversation> {
  const answer = await fetch(`/conversations/${id}`)
  if (answer.status === 401) throw new SessionExpired()
  if (!answer.ok) throw new Error(`La API respondió ${answer.status}.`)
  return (await answer.json()) as SavedConversation
}

export async function deleteConversation(id: number): Promise<void> {
  const answer = await fetch(`/conversations/${id}`, { method: 'DELETE' })
  if (answer.status === 401) throw new SessionExpired()
  if (!answer.ok) throw new Error(`La API respondió ${answer.status}.`)
}

export async function readAccount(): Promise<Account> {
  const answer = await fetch('/account')
  if (answer.status === 401) throw new SessionExpired()
  if (!answer.ok) throw new Error(`La API respondió ${answer.status}.`)
  return (await answer.json()) as Account
}

export async function* ask(
  question: string,
  signal: AbortSignal,
  conversationId?: number,
  onOpenConversation?: (id: number) => void,
  literal = false,
): AsyncGenerator<StreamEvent> {
  if (!usesRealApi()) {
    yield* simulate(question, signal, literal)
    return
  }

  let conversation: number
  try {
    conversation = conversationId ?? (await openConversation(signal))
  } catch (error) {
    if ((error as Error)?.name === 'AbortError') throw error
    if (error instanceof SessionExpired) throw error
    yield { event: 'error', reason: (error as Error).message }
    return
  }
  onOpenConversation?.(conversation)

  const queryId = crypto.randomUUID()

  const cancelOnServer = () => {
    void fetch(`/query/${queryId}`, { method: 'DELETE', keepalive: true }).catch(
      () => {},
    )
  }
  signal.addEventListener('abort', cancelOnServer, { once: true })

  try {
    const answer = await fetch(`/conversations/${conversation}/query`, {
      method: 'POST',
      headers: { 'content-type': 'application/json', accept: 'text/event-stream' },
      body: JSON.stringify({ question, query_id: queryId, literal }),
      signal: signal,
    })
    if (answer.status === 401) throw new SessionExpired()
    if (answer.status === 402) {
      const body = (await answer.json().catch(() => null)) as { detail?: string } | null
      throw new NoBalance(body?.detail ?? FALLBACK_NO_BALANCE)
    }
    if (!answer.ok || !answer.body) {
      yield { event: 'error', reason: `La API respondió ${answer.status}.` }
      return
    }
    yield* readSse(answer.body)
  } finally {
    signal.removeEventListener('abort', cancelOnServer)
  }
}

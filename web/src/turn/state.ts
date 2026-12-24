import type {
  Article,
  Citation,
  FailedCitation,
  Neighbor,
  RepealedEvent,
  StreamEvent,
  StageName,
} from '../sse/contract'
import { STAGES_ORDER } from '../sse/contract'

export type TurnPhase = 'idle' | 'in_progress' | 'settled'

export interface TurnState {
  phase: TurnPhase
  question: string
  rewritten: string | undefined
  walk: StageName[]
  stage: StageName | null
  verification: { done: number; total: number } | null
  terms: string[]
  subquestions: string[] | undefined
  articles: Article[]
  neighbors: Neighbor[] | undefined
  text: string | null
  citations: Citation[]
  failed: FailedCitation[]
  repeal: RepealedEvent | null
  error: string | null
}

export const EMPTY_TURN: TurnState = {
  phase: 'idle',
  question: '',
  rewritten: undefined,
  walk: [],
  stage: null,
  verification: null,
  terms: [],
  subquestions: undefined,
  articles: [],
  neighbors: undefined,
  text: null,
  citations: [],
  failed: [],
  repeal: null,
  error: null,
}

export const CANCELLED_REASON = 'Cancelaste la consulta.'

export type Action =
  | { kind: 'start'; question: string }
  | { kind: 'event'; event: StreamEvent }
  | { kind: 'cancel' }
  | { kind: 'reset' }

export function reduce(status: TurnState, action: Action): TurnState {
  switch (action.kind) {
    case 'start':
      return { ...EMPTY_TURN, phase: 'in_progress', question: action.question }

    case 'cancel':
      return status.phase === 'in_progress'
        ? { ...status, phase: 'settled', stage: null, error: CANCELLED_REASON }
        : status

    case 'reset':
      return EMPTY_TURN

    case 'event': {
      const e = action.event
      switch (e.event) {
        case 'stage': {
          const walk = status.walk.includes(e.stage)
            ? status.walk
            : [...status.walk, e.stage]
          return {
            ...status,
            walk,
            stage: e.stage,
            rewritten: e.stage === 'reformulando' ? e.question : status.rewritten,
            terms: e.stage === 'expandiendo' ? e.terms : status.terms,
            subquestions:
              e.stage === 'expandiendo' ? e.subquestions : status.subquestions,
            verification:
              e.stage === 'verificando'
                ? { done: e.done, total: e.total }
                : status.verification,
          }
        }

        case 'articles':
          return {
            ...status,
            articles: e.articles,
            neighbors: e.neighbors,
          }

        case 'answer':
          return {
            ...status,
            phase: 'settled',
            stage: null,
            text: e.text,
            citations: e.citations,
            failed: e.failed,
          }

        case 'no_answer':
          return {
            ...status,
            phase: 'settled',
            stage: null,
            text: null,
            articles: e.articles,
            failed: e.failed,
          }

        case 'repealed':
          return {
            ...status,
            phase: 'settled',
            stage: null,
            articles: [],
            repeal: e,
          }

        case 'error':
          return { ...status, phase: 'settled', stage: null, error: e.reason }

        default:
          return status
      }
    }

    default:
      return status
  }
}

export function expectedPath(status: TurnState): readonly StageName[] {
  const channel = STAGES_ORDER.filter(
    (stage) => stage !== 'reformulando' || status.walk.includes('reformulando'),
  )
  if (status.repeal) {
    return channel.filter((stage) => stage === 'reformulando' || stage === 'clasificando')
  }
  return channel
}

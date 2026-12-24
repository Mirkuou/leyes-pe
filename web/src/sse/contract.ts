export type QueryMode = 'exacta' | 'tecnica' | 'natural'

export type ArticleStatus = 'vigente' | 'modificado' | 'derogado'

export type Verdict = 'sostiene' | 'no_sostiene' | 'sin_veredicto'

export type FailureReason = 'no_recuperada' | 'no_sostenida' | 'juez_sin_veredicto'

export type RepealProvenance =
  | 'nota_del_editor'
  | 'clausula_derogatoria'
  | 'sin_constancia'

export type ValidityAction =
  | 'modificado'
  | 'derogado'
  | 'sustituido'
  | 'incorporado'
  | 'rectificado'
  | 'otro'

export interface Law {
  kind: string
  number: string
  summary: string
  publication_date: string | null
  consolidation_date: string | null
  source_url: string | null
}

export interface Article {
  id: number
  number: string
  order: number
  text: string
  status: ArticleStatus
  hierarchy: Record<string, string> | null
  in_force_from: string | null
  law: Law
  reference: string
}

export interface Citation {
  mark: number
  article: Article
  verdict: Verdict
  assertion: string
}

export interface FailedCitation {
  mark: number
  reason: FailureReason
  assertion: string
  article: Article | null
}

export type NeighborScope =
  | 'sin_articulado'
  | 'fuera_de_la_ventana'
  | 'no_consta'

export interface Neighbor {
  kind: string
  number: string
  scope: NeighborScope
  mentions?: number
}

export type StageName =
  | 'clasificando'
  | 'reformulando'
  | 'expandiendo'
  | 'recuperando'
  | 'redactando'
  | 'verificando'

export type StageEvent =
  | { event: 'stage'; stage: 'clasificando' }
  | { event: 'stage'; stage: 'reformulando'; question: string }
  | {
      event: 'stage'
      stage: 'expandiendo'
      terms: string[]
      subquestions?: string[]
    }
  | { event: 'stage'; stage: 'recuperando' }
  | { event: 'stage'; stage: 'redactando' }
  | { event: 'stage'; stage: 'verificando'; done: number; total: number }

export interface ArticlesEvent {
  event: 'articles'
  articles: Article[]
  mode: QueryMode
  neighbors?: Neighbor[]
}

export interface AnswerEvent {
  event: 'answer'
  text: string
  citations: Citation[]
  failed: FailedCitation[]
}

export interface NoAnswerEvent {
  event: 'no_answer'
  reason: 'citas_no_verificables' | 'sin_articulos'
  articles: Article[]
  failed: FailedCitation[]
}

export interface RepealedEvent {
  event: 'repealed'
  article: Article
  provenance: RepealProvenance
  repealed_by: string | null
  date: string | null
  note: string | null
}

export interface ErrorEvent {
  event: 'error'
  reason: string
}

export type StreamEvent =
  | StageEvent
  | ArticlesEvent
  | AnswerEvent
  | NoAnswerEvent
  | RepealedEvent
  | ErrorEvent

export const STAGES_ORDER: readonly StageName[] = [
  'reformulando',
  'clasificando',
  'expandiendo',
  'recuperando',
  'redactando',
  'verificando',
] as const

export const STAGE_LABEL: Record<StageName, string> = {
  clasificando: 'CLASIFICANDO',
  reformulando: 'REFORMULANDO',
  expandiendo: 'EXPANDIENDO',
  recuperando: 'RECUPERANDO',
  redactando: 'REDACTANDO',
  verificando: 'VERIFICANDO',
}

export interface ConversationRow {
  id: number
  created_at: string
  label: string | null
  turns: number
}

export interface SavedTurn {
  order: number
  question: string
  rewritten_question: string | null
  answer: string | null
  citations: Citation[] | null
  retrieved_articles: Article[] | null
  created_at: string
}

export interface SavedConversation {
  id: number
  created_at: string
  turns: SavedTurn[]
}

export type TransactionKind = 'deposito' | 'cargo'

export interface TransactionQuery {
  mode: QueryMode
  input_tokens: number
  output_tokens: number
}

export interface AccountTransaction {
  kind: TransactionKind
  amount_micros: number
  amount_text: string
  created_at: string
  query: TransactionQuery | null
}

export interface Account {
  balance_micros: number
  balance_text: string
  transactions: AccountTransaction[]
}


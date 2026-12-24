export interface Who {
  name: string
  email: string
  photo_url: string | null
}

export const SIGN_IN_PATH = '/auth/sign-in'

export class SessionExpired extends Error {
  constructor() {
    super('La sesión caducó.')
    this.name = 'SessionExpired'
  }
}

export class ServerUnreachable extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'ServerUnreachable'
  }
}

export async function readMe(): Promise<Who | null> {
  let answer: Response
  try {
    answer = await fetch('/auth/me')
  } catch {
    throw new ServerUnreachable('No hubo respuesta: el servidor puede estar apagado.')
  }
  if (answer.status === 401) return null
  if (!answer.ok) throw new ServerUnreachable(`El servidor contestó ${answer.status}.`)
  try {
    return (await answer.json()) as Who
  } catch {
    throw new ServerUnreachable('El servidor contestó algo que no se pudo leer.')
  }
}

export async function signOut(): Promise<void> {
  let answer: Response
  try {
    answer = await fetch('/auth/sign-out', { method: 'POST' })
  } catch {
    throw new ServerUnreachable('No hubo respuesta: el servidor puede estar apagado.')
  }
  if (!answer.ok) throw new ServerUnreachable(`El servidor contestó ${answer.status}.`)
}

export type Entry =
  | { status: 'ready' }
  | { status: 'no_credentials'; message: string }
  | { status: 'unreachable'; detail: string }

const FALLBACK_NO_CREDENTIALS =
  'El acceso con Google todavía no está configurado. El paso a paso está en docs/GOOGLE-LOGIN.md.'

export async function checkEntry(): Promise<Entry> {
  let answer: Response
  try {
    answer = await fetch(SIGN_IN_PATH, { redirect: 'manual' })
  } catch {
    return {
      status: 'unreachable',
      detail: 'No hubo respuesta: el servidor puede estar apagado.',
    }
  }
  if (answer.status === 503) {
    const body = (await answer.json().catch(() => null)) as { detail?: string } | null
    return { status: 'no_credentials', message: body?.detail ?? FALLBACK_NO_CREDENTIALS }
  }
  return { status: 'ready' }
}

export function signInFailed(): boolean {
  return new URLSearchParams(window.location.search).get('login') === 'error'
}

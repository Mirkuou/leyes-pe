import { useCallback, useEffect, useState } from 'react'

export type Theme = 'light' | 'dark'

const THEME_KEY = 'leyes_pe_theme'

const DARK_QUERY = '(prefers-color-scheme: dark)'

function chosen(): Theme | null {
  try {
    const stored = localStorage.getItem(THEME_KEY)
    return stored === 'light' || stored === 'dark' ? stored : null
  } catch {
    return null
  }
}

function fromSystem(): Theme {
  return window.matchMedia(DARK_QUERY).matches ? 'dark' : 'light'
}

function applyTheme(theme: Theme) {
  const root = document.documentElement
  root.classList.toggle('dark', theme === 'dark')
  root.style.colorScheme = theme === 'dark' ? 'dark' : 'light'
}

export function useTheme(): { theme: Theme; toggle: () => void } {
  const [theme, setTheme] = useState<Theme>(() => chosen() ?? fromSystem())

  useEffect(() => {
    applyTheme(theme)
  }, [theme])

  useEffect(() => {
    const query = window.matchMedia(DARK_QUERY)
    const onChanged = (e: MediaQueryListEvent) => {
      if (chosen() === null) setTheme(e.matches ? 'dark' : 'light')
    }
    query.addEventListener('change', onChanged)
    return () => query.removeEventListener('change', onChanged)
  }, [])

  const toggle = useCallback(() => {
    setTheme((current) => {
      const next: Theme = current === 'dark' ? 'light' : 'dark'
      try {
        localStorage.setItem(THEME_KEY, next)
      } catch {
      }
      return next
    })
  }, [])

  return { theme, toggle }
}

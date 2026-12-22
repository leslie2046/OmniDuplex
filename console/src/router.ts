import { useSyncExternalStore, type MouseEvent } from 'react'

// Only actual console pages may be intercepted or migrated from legacy bookmarks.
// API/auth/WebSocket endpoints and arbitrary fragments keep their native behavior.
const PAGE_PATH = /^\/(?:dashboard|sessions\/[A-Za-z0-9_-]{1,36}|guide(?:\/[A-Za-z0-9_-]+)?|users|providers|mcp|audit|settings(?:\/(?:limits|retention|alerts))?|alerts(?:\/(?:history|notifications))?|me|apps(?:\/[A-Za-z0-9_-]+(?:\/[A-Za-z0-9_-]+)?)?|playground(?:\/[A-Za-z0-9_-]+)?|services(?:\/[A-Za-z0-9_-]+(?:\/(?:performance|resources|alerts|operations))?)?)$/
const CHANGE = 'omniduplex:routechange'

export function getPath() {
  return location.pathname.replace(/\/+$/, '') || '/'
}

export function normalizeLegacyRoute() {
  if (location.pathname !== '/') return
  const path = '/' + location.hash.slice(1).replace(/^\//, '')
  if (PAGE_PATH.test(path)) {
    // Keep the existing history entry, query string and navigation state.
    history.replaceState(history.state, '', path + location.search)
  }
}

function subscribe(notify: () => void) {
  const sync = () => {
    normalizeLegacyRoute()
    notify()
  }
  window.addEventListener('popstate', sync)
  window.addEventListener('hashchange', sync)
  window.addEventListener(CHANGE, sync)
  return () => {
    window.removeEventListener('popstate', sync)
    window.removeEventListener('hashchange', sync)
    window.removeEventListener(CHANGE, sync)
  }
}

export function useRoute() {
  return useSyncExternalStore(subscribe, getPath)
}

function pageURL(path: string) {
  if (!path.startsWith('/') || path.startsWith('//')) return
  const url = new URL(path, location.origin)
  if (url.origin !== location.origin || url.hash || !PAGE_PATH.test(url.pathname)) return
  return url
}

export function navigate(path: string) {
  const url = pageURL(path)
  if (!url) return
  if (url.href === location.href) return
  history.pushState(null, '', url.pathname + url.search)
  window.dispatchEvent(new Event(CHANGE))
}

export function followLink(event: MouseEvent<HTMLElement>) {
  const anchor = event.currentTarget
  if (!(anchor instanceof HTMLAnchorElement) || event.defaultPrevented ||
      event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey ||
      (anchor.target && anchor.target !== '_self') || anchor.hasAttribute('download')) return
  const href = anchor.getAttribute('href')
  if (!href || !pageURL(href)) return
  event.preventDefault()
  navigate(href)
}


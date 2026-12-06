// Optional shared access code for a deployed demo (server env APP_ACCESS_CODE).
// Every /api request carries it as a header; EventSource and WebSocket URLs carry it as ?code=.
const KEY = 'vaaniseva-access-code'

export const getCode = () => {
  try { return localStorage.getItem(KEY) || '' } catch { return '' }
}
export const setCode = (code) => {
  try { localStorage.setItem(KEY, code) } catch { /* storage unavailable */ }
}
export const withCode = (url) => {
  const code = getCode()
  if (!code) return url
  return url + (url.includes('?') ? '&' : '?') + 'code=' + encodeURIComponent(code)
}

export function installAccessFetch() {
  const original = window.fetch.bind(window)
  window.fetch = (input, init = {}) => {
    const url = typeof input === 'string' ? input : input.url
    const isApi = url.startsWith('/api/')
    const code = getCode()
    if (isApi && code) init = { ...init, headers: { ...(init.headers || {}), 'X-Access-Code': code } }
    return original(input, init).then((r) => {
      if (isApi && r.status === 401) window.dispatchEvent(new Event('vaaniseva-auth-required'))
      return r
    })
  }
}

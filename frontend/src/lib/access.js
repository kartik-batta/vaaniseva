// HttpOnly cookie managed by browser. Never persist access codes.
try { localStorage.removeItem('vaaniseva-access-code') } catch { /* unavailable */ }
let workspace = ''
export const getWorkspace = () => workspace
export const setWorkspace = (id) => { workspace = id }
export const withCode = (url) => url
export function installAccessFetch() {
  const original = window.fetch.bind(window)
  window.fetch = (input, init = {}) => {
    const url = typeof input === 'string' ? input : input.url
    return original(input, init).then(r => {
      if (url.startsWith('/api/') && url !== '/api/login' && r.status === 401)
        window.dispatchEvent(new Event('vaaniseva-auth-required'))
      return r
    })
  }
}

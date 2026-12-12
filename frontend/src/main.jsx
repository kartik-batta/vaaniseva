import React from 'react'
import { createRoot } from 'react-dom/client'
import App from './App.jsx'
import './styles.css'
import { installAccessFetch } from './lib/access.js'

installAccessFetch()

createRoot(document.getElementById('root')).render(<App />)

// Only the built public shell is cached, never API responses or session data.
if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch(() => {})
}

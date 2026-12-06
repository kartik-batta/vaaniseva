import React from 'react'
import { createRoot } from 'react-dom/client'
import App from './App.jsx'
import './styles.css'
import { installAccessFetch } from './lib/access.js'

installAccessFetch()

createRoot(document.getElementById('root')).render(<App />)

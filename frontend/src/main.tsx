import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './app/App'
import { initializeGlassConfig } from './shared/glassConfig'
import './app/styles.css'
import './app/anthropic-chat.css'
import './app/anthropic-theme.css'
import './app/composer-queue.css'

initializeGlassConfig()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </React.StrictMode>,
)

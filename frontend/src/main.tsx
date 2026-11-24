import { createRoot } from 'react-dom/client'
import App from './App'
import './styles/workspace.css'
import './styles/demo-overrides.css'
import './styles/app.css'

createRoot(document.getElementById('root')!).render(<App />)

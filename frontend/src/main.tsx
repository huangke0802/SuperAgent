import { createRoot } from 'react-dom/client'
import App from './App'
// Design tokens and the `cv-*` controls come first; the workspace styles build on them.
import './styles/tokens.css'
import './styles/ui.css'
import './styles/workspace.css'
import './styles/demo-overrides.css'
import './styles/app.css'

createRoot(document.getElementById('root')!).render(<App />)

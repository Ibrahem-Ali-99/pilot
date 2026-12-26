import { CSPProvider } from "@base-ui/react/csp-provider"
import { StrictMode } from "react"
import { createRoot } from "react-dom/client"

import { App } from "./App"
import { ThemeProvider } from "./tailadmin/theme-context"
import "./index.css"

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {/* The server's content security policy refuses injected style elements. */}
    <CSPProvider disableStyleElements>
      <ThemeProvider>
        <App />
      </ThemeProvider>
    </CSPProvider>
  </StrictMode>,
)

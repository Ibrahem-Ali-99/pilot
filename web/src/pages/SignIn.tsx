import { useState, type FormEvent } from "react"

import { api, token, type ApiError } from "@/api"
import { HeroFlow } from "@/components/hero-flow"
import { Logo } from "@/layout/AppSidebar"
import { EyeCloseIcon, EyeIcon } from "@/tailadmin/icons"
import { Button } from "@/tailadmin/ui/button"
import { Input } from "@/tailadmin/ui/input"
import { Label } from "@/tailadmin/ui/label"

/** People sign in to one workspace, so there is nothing to choose. */
const WORKSPACE = "demo"

export function SignIn({ notice, onSignedIn }: { notice: string; onSignedIn: () => Promise<unknown> }) {
  const [error, setError] = useState("")
  const [busy, setBusy] = useState(false)
  const [visible, setVisible] = useState(false)
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setBusy(true)
    setError("")
    try {
      const body = { tenant: WORKSPACE, ...Object.fromEntries(form) }
      const session = await api<{ token: string }>("/v1/auth/login", { method: "POST", body })
      token.set(session.token)
      await onSignedIn()
    } catch (e) {
      setError((e as ApiError).status === 401 ? "The user name or password is wrong." : (e as ApiError).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    // Sign-in is dark whichever theme the console is set to.
    <div className="dark">
      <main className="flex min-h-svh w-full bg-page text-ink">
        <div className="flex w-full flex-col justify-center border-line bg-panel p-6 lg:w-[30rem] lg:shrink-0 lg:border-e xl:w-[34rem]">
          <div className="mx-auto w-full max-w-sm">
            <Logo className="mb-12" />
            <h1 className="text-heading-five font-bold text-ink">Sign in</h1>
            <p className="mt-1 mb-8 text-sm text-soft">Enter your user name and password.</p>
            <form className="space-y-5" onSubmit={submit}>
              {notice && <p role="status" className="rounded-lg border border-line bg-raised p-3 text-sm text-ink">{notice}</p>}
              <div>
                <Label htmlFor="username" className="mb-1.5 block text-ink dark:text-ink">User name</Label>
                <Input id="username" name="username" required autoComplete="username" autoFocus />
              </div>
              <div>
                <Label htmlFor="password" className="mb-1.5 block text-ink dark:text-ink">Password</Label>
                <div className="relative">
                  <Input id="password" name="password" type={visible ? "text" : "password"} required autoComplete="current-password" className="pe-12" />
                  <Button type="button" variant="ghost" size="icon-xs" className="absolute end-1.5 top-1.5 text-soft" aria-label={visible ? "Hide password" : "Show password"} onClick={() => setVisible((v) => !v)}>
                    {visible ? <EyeIcon /> : <EyeCloseIcon />}
                  </Button>
                </div>
              </div>
              {error && <p role="alert" className="rounded-lg border border-bad/30 bg-bad/10 p-3 text-sm text-bad">{error}</p>}
              <Button className="w-full" size="lg" type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</Button>
            </form>
          </div>
        </div>
        <div className="hidden flex-1 flex-col items-center justify-center gap-12 p-12 lg:flex">
          <div className="max-w-2xl text-center">
            <p className="text-heading-four font-bold text-balance text-ink">Entered once, read back, proven.</p>
            <p className="mx-auto mt-3 max-w-xl text-title-sm text-balance text-soft">PILOT moves approved records into business applications that have no integration, and shows what happened.</p>
          </div>
          <HeroFlow />
        </div>
      </main>
    </div>
  )
}

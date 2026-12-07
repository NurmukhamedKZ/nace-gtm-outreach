import Link from 'next/link'
import { getMode } from '@/lib/db'
import { setMode } from './actions'

// Rendered by each page, not the layout: layouts are not re-rendered on navigation and the badge would go stale.
export async function Header() {
  const mode = await getMode()
  const live = mode === 'live'
  return (
    <header className="flex items-center gap-4 border-b border-zinc-200 px-4 py-2">
      <strong>Nace outreach</strong>
      <nav className="flex gap-3">
        <Link href="/">Inbox</Link>
        <Link href="/leads">Leads</Link>
        <Link href="/insights">Insights</Link>
        <Link href="/templates">Templates</Link>
      </nav>
      {/* key: remount after switching so the confirm popover closes */}
      <details key={mode} className="relative ml-auto">
        <summary className={`list-none rounded px-3 py-1 font-bold text-white ${live ? 'bg-red-600' : 'bg-zinc-600'}`}>
          {live ? 'LIVE' : 'DRY-RUN'} ▾
        </summary>
        <form action={setMode} className="absolute right-0 z-20 mt-1 w-64 rounded border border-zinc-300 bg-white p-3 shadow-lg">
          <p className="mb-2">
            {live
              ? 'Switch to DRY-RUN? Send buttons are hidden and nothing is recorded as contacted.'
              : 'Switch to LIVE? Send buttons appear and “Mark sent” records a real contact.'}
          </p>
          <button className="btn" name="mode" value={live ? 'dry-run' : 'live'}>
            Switch to {live ? 'DRY-RUN' : 'LIVE'}
          </button>
        </form>
      </details>
    </header>
  )
}

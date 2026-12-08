import Link from 'next/link'
import { getMode } from '@/lib/db'
import { setMode } from './actions'

// Rendered by each page, not the layout: layouts are not re-rendered on navigation and the badge would go stale.
const NAV = [['/', 'Inbox'], ['/repos', 'Repos'], ['/leads', 'Leads'], ['/insights', 'Insights'], ['/templates', 'Templates']] as const

export async function Header({ active }: { active: (typeof NAV)[number][0] }) {
  const mode = await getMode()
  const live = mode === 'live'
  return (
    <>
    <header className="flex items-center gap-4 border-b border-hairline bg-chrome px-4 py-2">
      <strong className="font-semibold tracking-tight">Nace outreach</strong>
      <nav className="flex gap-1">
        {NAV.map(([href, label]) => (
          <Link key={href} href={href} aria-current={href === active ? 'page' : undefined} className="rounded-md px-2 py-1 font-medium text-ink-subtle hover:bg-surface-2 hover:text-ink aria-[current=page]:bg-surface-2 aria-[current=page]:text-ink aria-[current=page]:underline aria-[current=page]:underline-offset-4">
            {label}
          </Link>
        ))}
      </nav>
      {/* key: remount after switching so the confirm popover closes */}
      <details key={mode} className="relative ml-auto">
        <summary className={`pill list-none ${live ? 'border-danger bg-danger text-canvas' : ''}`}>
          {live ? 'LIVE' : 'DRY-RUN'} ▾
        </summary>
        <form action={setMode} className="popover absolute right-0 z-20 mt-1 w-64">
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
    <div className="art-strip" aria-hidden />
    </>
  )
}

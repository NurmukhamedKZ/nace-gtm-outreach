import type { Metadata } from 'next'
import './globals.css'

export const dynamic = 'force-dynamic' // every screen reads the live DB
export const metadata: Metadata = { title: 'Nace outreach' }

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="flex h-screen flex-col">{children}</body>
    </html>
  )
}

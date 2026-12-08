import type { Metadata } from 'next'
import { Geist_Mono, Inter, Newsreader } from 'next/font/google'
import './globals.css'

const inter = Inter({ subsets: ['latin', 'latin-ext', 'cyrillic'], variable: '--font-inter' })
const serif = Newsreader({ subsets: ['latin', 'latin-ext'], variable: '--font-newsreader' })
const mono = Geist_Mono({ subsets: ['latin', 'latin-ext', 'cyrillic'], variable: '--font-geist-mono' })

export const dynamic = 'force-dynamic' // every screen reads the live DB
export const metadata: Metadata = { title: 'Nace outreach' }

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${inter.variable} ${serif.variable} ${mono.variable}`}>
      <body className="flex h-screen flex-col">{children}</body>
    </html>
  )
}

import { db } from '@/lib/db'

const toReferral = () =>
  new Response(null, {
    status: 302,
    headers: { Location: process.env.REFERRAL_URL || 'https://console.nace.ai', 'Cache-Control': 'no-store' },
  })

// ponytail: mail scanners that GET the link count as clicks; filter by user-agent if the numbers look off
export async function GET(req: Request, { params }: { params: Promise<{ token: string }> }) {
  const { token } = await params
  try {
    const ua = (req.headers.get('user-agent') ?? '').slice(0, 200)
    await db.execute({
      sql: "INSERT INTO events (lead_id,type,at,meta) SELECT id,'click',?,? FROM leads WHERE token=?",
      args: [new Date().toISOString(), JSON.stringify({ ua }), token],
    })
  } catch (e) {
    console.error('click not recorded:', e instanceof Error ? e.message : e)
  }
  return toReferral()
}

export const HEAD = toReferral

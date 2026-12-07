import { logClick } from '@/lib/db'

const toReferral = () =>
  new Response(null, {
    status: 302,
    headers: { Location: process.env.REFERRAL_URL || 'https://console.nace.ai', 'Cache-Control': 'no-store' },
  })

export async function GET(req: Request, { params }: { params: Promise<{ token: string }> }) {
  const { token } = await params
  try {
    await logClick(token, req.headers.get('user-agent') ?? '')
  } catch (e) {
    console.error('click not recorded:', e instanceof Error ? e.message : e)
  }
  return toReferral()
}

export const HEAD = toReferral

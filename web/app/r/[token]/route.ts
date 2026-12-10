import { logClick } from '@/lib/db'
import { clickDestination } from '@/lib/logic'

const redirect = (location: string) =>
  new Response(null, { status: 302, headers: { Location: location, 'Cache-Control': 'no-store' } })
const referral = () => process.env.REFERRAL_URL || 'https://console.nace.ai'

export async function GET(req: Request, { params }: { params: Promise<{ token: string }> }) {
  const { token } = await params
  let product: string | null = null
  try {
    product = await logClick(token, req.headers.get('user-agent') ?? '')
  } catch (e) {
    console.error('click not recorded:', e instanceof Error ? e.message : e)
  }
  return redirect(clickDestination(product, referral()))
}

export const HEAD = () => redirect(referral()) // link previews: no click is recorded, no lead is looked up

import { NextResponse, type NextRequest } from 'next/server'
import { authorized, isPublic } from './lib/auth'

export function proxy(req: NextRequest) {
  if (isPublic(req.method, req.nextUrl.pathname) || authorized(req.headers.get('authorization'))) return NextResponse.next()
  return new NextResponse('Authentication required', {
    status: 401,
    headers: { 'WWW-Authenticate': 'Basic realm="Outreach", charset="UTF-8"' },
  })
}

export const config = { matcher: ['/((?!_next/static|favicon.ico).*)'] }

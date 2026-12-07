/** Basic auth: any username, password = DASHBOARD_PASSWORD. No password is allowed only off Vercel. */
export function authorized(header: string | null, password = process.env.DASHBOARD_PASSWORD, deployed = !!process.env.VERCEL) {
  if (!password) return !deployed
  if (!header?.startsWith('Basic ')) return false
  const decoded = Buffer.from(header.slice(6), 'base64').toString()
  return decoded.slice(decoded.indexOf(':') + 1) === password
}

export const isPublic = (method: string, pathname: string) =>
  (method === 'GET' || method === 'HEAD') && /^\/r\/[^/]+$/.test(pathname)

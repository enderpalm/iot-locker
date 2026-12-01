import { useCallback, useEffect, useRef, useState } from 'react'
import { BrowserRouter, Link, Navigate, NavLink, Outlet, Route, Routes, useLocation } from 'react-router-dom'
import { Bell, Menu, X } from 'lucide-react'
import { Logo } from './art'
import { Toaster } from './ui'
import { api, events, getToken, useMe, useMode } from './api'
import { ago, appPath } from './status'
import { BrocCorner, Landing, Login, NotFound, StateScreen, StyleGuide } from './pages/public'
import { Drop, DropProgress } from './pages/courier'
import { Invite, NewOrder, Notifications, Orders, Pickup, Settings, type Note } from './pages/recipient'
import { AdminAlerts, AdminDashboard, AdminDatabase, AdminHealth, AdminInvites, AdminLayout, AdminMaintenance, AdminOverdue, AdminOverview, AdminUsers } from './pages/admin'

function BellMenu() {
  const [open, setOpen] = useState(false)
  const [items, setItems] = useState<Note[]>([])
  const [unread, setUnread] = useState(0)
  const ref = useRef<HTMLDivElement>(null)
  const load = useCallback(() => api<{ items: Note[]; unread_count: number }>('/notifications?limit=5')
    .then(r => { setItems(r.items); setUnread(r.unread_count) }, () => {}), [])
  useEffect(() => { load(); return events('/events', { notification: load, order_status: load }, load) }, [load])
  useEffect(() => {
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === 'Escape' : !ref.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', close); document.addEventListener('keydown', close)
    return () => { document.removeEventListener('mousedown', close); document.removeEventListener('keydown', close) }
  }, [])
  return (
    <div ref={ref} style={{ position: 'relative' }}>
      <button className="icon-btn" aria-label={`Notifications, ${unread} unread`} aria-expanded={open} onClick={() => setOpen(o => !o)}>
        <Bell size={22} strokeWidth={2.5} />{unread > 0 && <span className="badge">{unread}</span>}
      </button>
      {open && (
        <div className="dropdown">
          {items.length === 0 ? <p className="muted" style={{ padding: '12px 4px', margin: 0 }}>Nothing yet.</p> : <ul className="list">
            {items.map(n => (
              <li key={n.id} className={n.read_at ? undefined : 'unread'}>
                {appPath(n.link) ? <Link to={appPath(n.link)!} onClick={() => setOpen(false)}><b>{n.title}</b></Link> : <b>{n.title}</b>}
                <div className="small muted">{ago(n.created_at)}</div>
              </li>
            ))}
          </ul>}
          <Link to="/notifications" onClick={() => setOpen(false)} className="see-all">See all notifications</Link>
        </div>
      )}
    </div>
  )
}

/** full = signed-in nav and bell; bare = logo only (courier, pickup, invite, landing). */
function Shell({ full }: { full?: boolean }) {
  const [menu, setMenu] = useState(false)
  const { pathname } = useLocation()
  const { mock, demo } = useMode()
  const { me, err } = useMe()
  useEffect(() => { setMenu(false); window.scrollTo(0, 0) }, [pathname])
  if (full && (!getToken() || err?.status === 401)) return <Navigate to="/login" replace state={{ from: pathname }} />
  const nav = [['/orders', 'Orders'], ['/notifications', 'Notifications'], ['/settings', 'Settings'],
    ...(me && me.role !== 'recipient' ? [['/admin', 'Admin']] : [])]
  return (
    <>
      <a href="#main" className="skip">Skip to content</a>
      {mock && <div className="ribbon">Mock mode: <b>{demo ? 'fake locker and demo data' : 'the locker is simulated, accounts are real'}</b>.</div>}
      <header className="topbar">
        <div className="wrap">
          <Link to={getToken() ? '/orders' : '/'} className="brand"><Logo /><span><small>The Anti-Fanum Tax</small>Vault</span></Link>
          {full && <>
            <nav className="nav" aria-label="Main">{nav.map(([to, l]) => <NavLink key={to} to={to}>{l}</NavLink>)}</nav>
            <div className="topbar-end">
              <BellMenu />
              <button className="icon-btn menu-btn" aria-label="Menu" aria-expanded={menu} onClick={() => setMenu(m => !m)}>{menu ? <X /> : <Menu />}</button>
            </div>
          </>}
        </div>
        {full && menu && <nav className="mobile-nav" aria-label="Mobile">{nav.map(([to, l]) => <NavLink key={to} to={to}>{l}</NavLink>)}</nav>}
      </header>
      <main id="main"><Outlet /></main>
      <Toaster />
    </>
  )
}

/** Admin pages are for admins only; recipients who type the URL go back to their orders. */
function AdminOnly() {
  const { me } = useMe()
  if (!me) return null
  return me.role === 'recipient' ? <Navigate to="/orders" replace /> : <AdminLayout />
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        {/* Separate keys: React must not carry the signed-out shell's state into the signed-in one. */}
        <Route element={<Shell key="public" />}>
          <Route path="/" element={<Landing />} />
          <Route path="/login" element={<Login />} />
          <Route path="/drop" element={<Drop />} />
          <Route path="/drop/:id" element={<DropProgress />} />
          <Route path="/pickup/:token" element={<Pickup />} />
          <Route path="/invite/:token" element={<Invite />} />
          <Route path="/styleguide" element={<StyleGuide />} />
          <Route path="/broc" element={<BrocCorner />} />
          <Route path="/state/:kind" element={<StateScreen />} />
          <Route path="*" element={<NotFound />} />
        </Route>
        <Route element={<Shell full key="signed-in" />}>
          <Route path="/orders" element={<Orders />} />
          <Route path="/orders/new" element={<NewOrder />} />
          <Route path="/notifications" element={<Notifications />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="/admin" element={<AdminOnly />}>
            <Route index element={<AdminOverview />} />
            <Route path="dashboard" element={<AdminDashboard />} />
            <Route path="database" element={<AdminDatabase />} />
            <Route path="users" element={<AdminUsers />} />
            <Route path="overdue" element={<AdminOverdue />} />
            <Route path="health" element={<AdminHealth />} />
            <Route path="invites" element={<AdminInvites />} />
            <Route path="alerts" element={<AdminAlerts />} />
            <Route path="maintenance" element={<AdminMaintenance />} />
          </Route>
        </Route>
      </Routes>
    </BrowserRouter>
  )
}

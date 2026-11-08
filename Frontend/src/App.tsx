import { useEffect, useRef, useState } from 'react'
import { BrowserRouter, Link, NavLink, Outlet, Route, Routes, useLocation } from 'react-router-dom'
import { Bell, Menu, X } from 'lucide-react'
import { Logo } from './art'
import { Toaster } from './ui'
import { notifications } from './mock'
import { BrocCorner, Landing, Login, NotFound, Screens, StateScreen, StyleGuide } from './pages/public'
import { Drop, DropProgress } from './pages/courier'
import { Invite, NewOrder, Notifications, Orders, Pickup, Settings } from './pages/recipient'
import { AdminAlerts, AdminHealth, AdminInvites, AdminLayout, AdminOverdue, AdminOverview, AdminUsers } from './pages/admin'

const NAV = [['/orders', 'Orders'], ['/notifications', 'Notifications'], ['/settings', 'Settings'], ['/admin', 'Admin']]

function BellMenu() {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const unread = notifications.filter(n => n.unread).length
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
          <ul className="list">
            {notifications.slice(0, 5).map(n => (
              <li key={n.id} className={n.unread ? 'unread' : undefined}>
                <b>{n.title}</b><div className="small muted">{n.time}</div>
              </li>
            ))}
          </ul>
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
  useEffect(() => { setMenu(false); window.scrollTo(0, 0) }, [pathname])
  return (
    <>
      <a href="#main" className="skip">Skip to content</a>
      <div className="ribbon">Mock mode: <b>demo data</b>. <Link to="/screens" style={{ color: 'inherit' }}>All screens</Link></div>
      <header className="topbar">
        <div className="wrap">
          <Link to="/" className="brand"><Logo /><span><small>The Anti-Fanum Tax</small>Vault</span></Link>
          {full && <>
            <nav className="nav" aria-label="Main">{NAV.map(([to, l]) => <NavLink key={to} to={to}>{l}</NavLink>)}</nav>
            <div className="topbar-end">
              <BellMenu />
              <button className="icon-btn menu-btn" aria-label="Menu" aria-expanded={menu} onClick={() => setMenu(m => !m)}>{menu ? <X /> : <Menu />}</button>
            </div>
          </>}
        </div>
        {full && menu && <nav className="mobile-nav" aria-label="Mobile">{NAV.map(([to, l]) => <NavLink key={to} to={to}>{l}</NavLink>)}</nav>}
      </header>
      <main id="main"><Outlet /></main>
      <Toaster />
    </>
  )
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<Shell />}>
          <Route path="/" element={<Landing />} />
          <Route path="/login" element={<Login />} />
          <Route path="/drop" element={<Drop />} />
          <Route path="/drop/:id" element={<DropProgress />} />
          <Route path="/pickup/:token" element={<Pickup />} />
          <Route path="/invite/:token" element={<Invite />} />
          <Route path="/screens" element={<Screens />} />
          <Route path="/styleguide" element={<StyleGuide />} />
          <Route path="/broc" element={<BrocCorner />} />
          <Route path="/state/:kind" element={<StateScreen />} />
          <Route path="*" element={<NotFound />} />
        </Route>
        <Route element={<Shell full />}>
          <Route path="/orders" element={<Orders />} />
          <Route path="/orders/new" element={<NewOrder />} />
          <Route path="/notifications" element={<Notifications />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="/admin" element={<AdminLayout />}>
            <Route index element={<AdminOverview />} />
            <Route path="users" element={<AdminUsers />} />
            <Route path="overdue" element={<AdminOverdue />} />
            <Route path="health" element={<AdminHealth />} />
            <Route path="invites" element={<AdminInvites />} />
            <Route path="alerts" element={<AdminAlerts />} />
          </Route>
        </Route>
      </Routes>
    </BrowserRouter>
  )
}

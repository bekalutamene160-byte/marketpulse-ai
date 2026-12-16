/**
 * The authenticated application shell (blueprint 13.1, 13.10): sidebar navigation,
 * workspace (organization) selector, user menu with sign-out.
 *
 * Responsive: under 768px the sidebar becomes an off-canvas menu behind a top-bar
 * button (aria-expanded, Escape to close). The skip link is the first tab stop on
 * every page. Navigation uses semantic landmarks so screen readers can jump.
 *
 * v10 design system: every navigation item carries an inline SVG icon, the
 * active route glows, the topbar shows a breadcrumb chip + org avatar, and
 * routed pages fade in (motion) instead of popping. v10.1: the entrance fade
 * is a plain keyed motion.div — see the render comment for why the
 * AnimatePresence cross-fade had to go.
 */

import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { Suspense } from "react";
import { motion } from "framer-motion";
import { PageFallback } from "./PageFallback";
import { ConnectionBanner } from "./ConnectionBanner";
import { CommandPalette, ToastStack } from "../components/ui/Advanced";
import {
  currentConnectionState,
  subscribeConnectionState,
  type ConnectionState,
} from "../lib/connection";

import { useLogout, useSession, useSwitchOrganization } from "../features/auth/useSession";
import {
  IconActivity,
  IconBell,
  IconBox,
  IconDatabase,
  IconGlobe,
  IconPulse,
  IconPlug,
  IconReport,
  IconScale,
  IconShield,
  IconSparkles,
  IconTarget,
  IconTrending,
  IconUpload,
  IconUsers,
  IconVoice,
} from "../components/ui/icons";

const CONNECTION_LABEL: Record<ConnectionState, { text: string; dotClass: string }> = {
  ok: { text: "Live", dotClass: "mp-live-dot" },
  degraded: { text: "Degraded", dotClass: "mp-live-dot mp-live-dot--degraded" },
  unreachable: { text: "Offline", dotClass: "mp-live-dot mp-live-dot--offline" },
};

/**
 * The topbar status pill. Before v9.7.3 this spot showed a decorative
 * "MARKET INTELLIGENCE" label with a green dot that NEVER changed — fake
 * status chrome. It now reports the real shared connection state (the same
 * signal the ConnectionBanner reacts to), so the pill is honest.
 */
function ConnectionIndicator() {
  const [state, setState] = useState<ConnectionState>(currentConnectionState());
  useEffect(() => subscribeConnectionState((next) => { setState(next); }), []);
  const label = CONNECTION_LABEL[state];
  return (
    <div className="hidden items-center gap-2 sm:flex" role="status" aria-live="polite">
      <span className={label.dotClass} aria-hidden="true" />
      <span className="text-[11px] font-medium tracking-wide text-ink-400">{label.text}</span>
    </div>
  );
}

interface NavItem {
  to: string;
  label: string;
  end: boolean;
  icon: React.ReactNode;
}

interface NavGroup {
  label: string;
  items: NavItem[];
}

const NAV_GROUPS: NavGroup[] = [
  { label: "Workspace", items: [
    { to: "/", label: "Overview", end: true, icon: <IconPulse /> },
    { to: "/catalogue", label: "Catalogue", end: false, icon: <IconBox /> },
    { to: "/imports", label: "Import", end: false, icon: <IconUpload /> },
  ] },
  { label: "Market intelligence", items: [
    { to: "/competitors", label: "Competitors", end: false, icon: <IconScale /> },
    { to: "/price-intelligence", label: "Price intelligence", end: false, icon: <IconTrending /> },
    { to: "/trends", label: "Global trends", end: false, icon: <IconGlobe /> },
    { to: "/voice", label: "Customer voice", end: false, icon: <IconVoice /> },
    { to: "/opportunities", label: "Opportunities", end: false, icon: <IconTarget /> },
  ] },
  { label: "Research & activity", items: [
    { to: "/analyst", label: "AI Analyst", end: false, icon: <IconSparkles /> },
    { to: "/notifications", label: "Notifications", end: false, icon: <IconBell /> },
    { to: "/reports", label: "Reports", end: false, icon: <IconReport /> },
  ] },
  { label: "System", items: [
    { to: "/sources", label: "Sources", end: false, icon: <IconPlug /> },
    { to: "/monitoring", label: "Monitoring", end: false, icon: <IconActivity /> },
    { to: "/members", label: "Members", end: false, icon: <IconUsers /> },
    { to: "/status", label: "System status", end: false, icon: <IconShield /> },
  ] },
];

const PREFETCH_ROUTE: Record<string, () => Promise<unknown>> = {
  "/": () => import("../features/overview/OverviewPage"),
  "/catalogue": () => import("../features/catalogue/CataloguePage"),
  "/imports": () => import("../features/imports/ImportPage"),
  "/sources": () => import("../features/sources/SourcesPage"),
  "/competitors": () => import("../features/competitors/CompetitorsPage"),
  "/notifications": () => import("../features/notifications/NotificationsPage"),
  "/trends": () => import("../features/trends/TrendsPage"),
  "/voice": () => import("../features/voice/CustomerVoicePage"),
  "/opportunities": () => import("../features/opportunities/OpportunitiesPage"),
  "/analyst": () => import("../features/analyst/AnalystPage"),
  "/price-intelligence": () => import("../features/price/PriceIntelligencePage"),
  "/reports": () => import("../features/reports/ReportsPage"),
  "/monitoring": () => import("../features/monitoring/MonitoringPage"),
  "/members": () => import("../features/members/MembersPage"),
  "/status": () => import("../features/status/StatusPage"),
};

function classNames(...parts: Array<string | false>): string {
  return parts.filter(Boolean).join(" ");
}

/** Organization initials for the avatar chip ("Acme Retail" -> "AR"). */
function orgInitials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word.charAt(0).toUpperCase())
    .join("");
}

export function AppShell() {
  const session = useSession();
  const logout = useLogout();
  const switchOrg = useSwitchOrganization();
  const navigate = useNavigate();
  const location = useLocation();
  const currentPage = NAV_GROUPS.flatMap((group) => group.items).find((item) =>
    item.end ? location.pathname === item.to : location.pathname.startsWith(item.to),
  )?.label ?? "Market intelligence";
  const [menuOpen, setMenuOpen] = useState(false);
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const navRef = useRef<HTMLElement>(null);
  // v10.3: the Ctrl/⌘+K command palette — keyboard-first navigation across
  // every surface (Linear/Vercel pattern), mounted once at the shell level.
  const [paletteOpen, setPaletteOpen] = useState(false);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  // Escape closes the mobile menu; focus returns to the toggle button.
  useEffect(() => {
    if (!menuOpen) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setMenuOpen(false);
        menuButtonRef.current?.focus();
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [menuOpen]);

  const me = session.data;
  const memberships = me?.memberships ?? [];
  const active = me?.active_organization ?? null;

  function onSwitchOrg(organizationId: string) {
    if (organizationId === "") return;
    switchOrg.mutate(organizationId);
  }

  function onLogout() {
    logout.mutate(undefined, {
      onSuccess: () => {
        void navigate("/login", { replace: true });
      },
    });
  }

  return (
    <div className="flex min-h-dvh flex-col md:flex-row">
      <a href="#main-content" className="skip-link">
        Skip to content
      </a>

      {/* Mobile top bar */}
      <header className="mp-mobile-bar flex items-center justify-between px-4 py-3 md:hidden">
        <span className="font-semibold tracking-wide text-gold-300">MARKETPULSE <span className="text-ink-100">AI</span></span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            className="mp-menu-toggle rounded-lg px-3 py-1.5 text-sm text-ink-100"
            aria-haspopup="dialog"
            onClick={() => { setPaletteOpen(true); }}
          >
            Search
          </button>
          <button
            ref={menuButtonRef}
            type="button"
            className="mp-menu-toggle rounded-lg px-3 py-1.5 text-sm text-ink-100"
            aria-expanded={menuOpen}
            aria-controls="app-sidebar"
            onClick={() => {
              setMenuOpen((open) => !open);
            }}
          >
            {menuOpen ? "Close menu" : "Open menu"}
          </button>
        </div>
      </header>

      {/* Sidebar (off-canvas on mobile) */}
      <aside
        id="app-sidebar"
        ref={navRef}
        className={classNames(
          // v8.2 E2E fix: without overflow-y-auto, sidebar content below the
          // fold on laptop-height viewports (720 px) was UNREACHABLE — no
          // scroll, no click (hit-target null), which hung the browser gate
          // and would have hidden the same problem from real users.
          "mp-sidebar md:sticky md:top-0 md:flex md:h-dvh md:w-[276px] md:flex-col md:overflow-y-auto",
          menuOpen ? "block" : "hidden md:flex",
        )}
      >
        <div className="mp-brand hidden px-6 pb-5 pt-7 md:block">
          <div className="flex items-center gap-3">
            <span className="mp-brand-mark">M</span>
            <div>
              <span className="block text-[15px] font-bold tracking-[0.14em] text-ink-50">MARKETPULSE</span>
              <span className="block text-[10px] font-semibold tracking-[0.32em] text-gold-300">INTELLIGENCE</span>
            </div>
          </div>
          <p className="mt-4 max-w-[210px] text-xs leading-relaxed text-ink-400">Know the market. Anticipate the move.</p>
        </div>

        <nav aria-label="Main navigation" className="mp-navigation px-3 py-3">
          {NAV_GROUPS.map((group) => (
            <div className="mb-5" key={group.label}>
              <p className="mp-nav-group-label px-3 pb-2">{group.label}</p>
              <ul className="flex flex-col gap-1">
                {group.items.map((item) => (
                  <li key={item.to}>
                    <NavLink
                      to={item.to}
                      end={item.end}
                      className={({ isActive }) => classNames(
                        "mp-nav-link flex items-center gap-3 rounded-lg px-3 py-2.5 text-[13px]",
                        isActive ? "is-active" : "",
                      )}
                      onClick={() => { setMenuOpen(false); }}
                      onMouseEnter={() => { void PREFETCH_ROUTE[item.to]?.(); }}
                      onFocus={() => { void PREFETCH_ROUTE[item.to]?.(); }}
                    >
                      {item.icon}
                      {item.label}
                    </NavLink>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </nav>

        <div className="mp-account mt-auto space-y-3 px-4 py-4">
          <div className="flex items-center gap-2.5">
            <span className="mp-org-avatar" aria-hidden="true">
              {active !== null ? orgInitials(active.display_name) : "·"}
            </span>
            <div className="min-w-0">
              <p className="truncate text-[13px] font-semibold text-ink-100" title={active?.display_name ?? ""}>
                {active?.display_name ?? "No organization"}
              </p>
              <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-ink-400">
                {memberships.find((m) => m.organization_id === active?.id)?.role ?? "member"}
              </p>
            </div>
          </div>

          <label className="block text-xs font-medium uppercase tracking-wide text-ink-400">
            Organization
            <select
              className="mp-select mt-1 w-full rounded-lg px-3 py-2 text-sm text-ink-50"
              value={active?.id ?? ""}
              onChange={(event) => {
                onSwitchOrg(event.target.value);
              }}
              disabled={memberships.length < 2 || switchOrg.isPending}
            >
              {memberships.length === 0 && <option value="">No organization</option>}
              {memberships.map((membership) => (
                <option key={membership.organization_id} value={membership.organization_id}>
                  {membership.display_name} ({membership.role})
                </option>
              ))}
            </select>
          </label>

          <p className="truncate text-sm text-ink-200" title={me?.user.email ?? ""}>
            {me?.user.email ?? "…"}
          </p>
          <button
            type="button"
            className="mp-signout w-full rounded-lg px-3 py-2 text-sm text-ink-200 disabled:opacity-60"
            onClick={onLogout}
            disabled={logout.isPending}
          >
            {logout.isPending ? "Signing out…" : "Sign out"}
          </button>
        </div>
      </aside>

      <main id="main-content" className="mp-main min-w-0 flex-1">
        <div className="mp-topbar">
          <div className="flex min-w-0 items-center gap-3">
            <span className="mp-topbar-kicker">WORKSPACE</span>
            <span className="mp-topbar-divider" />
            <span className="mp-breadcrumb-chip" aria-hidden="true">
              <IconDatabase size={13} className="" />
              {currentPage}
            </span>
            <span className="truncate text-sm font-medium text-ink-100">{currentPage}</span>
          </div>
          <div className="flex items-center gap-3">
            <button
              type="button"
              className="mp-breadcrumb-chip hidden items-center gap-2 sm:inline-flex"
              aria-haspopup="dialog"
              onClick={() => { setPaletteOpen(true); }}
              title="Open the command palette (Ctrl+K)"
            >
              Search
              <kbd className="mp-kbd">Ctrl K</kbd>
            </button>
            <ConnectionIndicator />
          </div>
        </div>
        <div className="mp-content mp-page px-4 py-6 md:px-8 md:py-8">
          <ConnectionBanner />
          <Suspense fallback={<PageFallback />}>
            {/* v10.1: every routed page still gets its entrance animation via
                the pathname key. AnimatePresence mode="wait" is GONE on
                purpose: with lazy routes + react-query settling mid-enter it
                mounted the page a second time ~100 ms after the first paint,
                silently wiping form text the visitor had already typed (the
                e2e walkthrough caught it as a stuck-disabled Connect button).
                The old exit fade only ever covered 140 ms of an instant DOM
                swap; the entrance fade alone reads the same to the eye. */}
            <motion.div
              key={location.pathname}
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.16, ease: "easeOut" }}
            >
              <Outlet />
            </motion.div>
          </Suspense>
        </div>
      </main>

      <CommandPalette open={paletteOpen} onClose={() => { setPaletteOpen(false); }} />
      <ToastStack />
    </div>
  );
}

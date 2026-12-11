/**
 * Route table (blueprint 14.1 route groups, Phase 2 subset).
 *
 * /login and /register are public; everything under / requires a session
 * (ProtectedRoute redirects to /login and remembers the target). The catch-all
 * route keeps unknown URLs inside the shell instead of a blank page.
 *
 * v8.2 performance: every feature page is a LAZY route (React.lazy). The v8
 * bundle eagerly imported all 17 pages — the first open compiled the whole app
 * (recharts + framer-motion included), which is the "too slow to open"
 * complaint. Now the first paint ships only the shell + the visited page; each
 * other page loads on demand with a shared fallback. Auth pages stay eager:
 * they are tiny and the login must never wait on a chunk round-trip.
 */

import { lazy } from "react";
import { createBrowserRouter, Navigate } from "react-router-dom";

import { AppShell } from "./AppShell";
import { LoginPage } from "../features/auth/LoginPage";
import { ProtectedRoute } from "../features/auth/ProtectedRoute";
import { RegisterPage } from "../features/auth/RegisterPage";

const OverviewPage = lazy(() =>
  import("../features/overview/OverviewPage").then((m) => ({ default: m.OverviewPage })),
);
const CataloguePage = lazy(() =>
  import("../features/catalogue/CataloguePage").then((m) => ({ default: m.CataloguePage })),
);
const ProductDetailPage = lazy(() =>
  import("../features/catalogue/ProductDetailPage").then((m) => ({ default: m.ProductDetailPage })),
);
const ImportPage = lazy(() =>
  import("../features/imports/ImportPage").then((m) => ({ default: m.ImportPage })),
);
const SourcesPage = lazy(() =>
  import("../features/sources/SourcesPage").then((m) => ({ default: m.SourcesPage })),
);
const CompetitorsPage = lazy(() =>
  import("../features/competitors/CompetitorsPage").then((m) => ({ default: m.CompetitorsPage })),
);
const NotificationsPage = lazy(() =>
  import("../features/notifications/NotificationsPage").then((m) => ({ default: m.NotificationsPage })),
);
const TrendsPage = lazy(() =>
  import("../features/trends/TrendsPage").then((m) => ({ default: m.TrendsPage })),
);
const OpportunitiesPage = lazy(() =>
  import("../features/opportunities/OpportunitiesPage").then((m) => ({ default: m.OpportunitiesPage })),
);
const AnalystPage = lazy(() =>
  import("../features/analyst/AnalystPage").then((m) => ({ default: m.AnalystPage })),
);
const CustomerVoicePage = lazy(() =>
  import("../features/voice/CustomerVoicePage").then((m) => ({ default: m.CustomerVoicePage })),
);
const PriceIntelligencePage = lazy(() =>
  import("../features/price/PriceIntelligencePage").then((m) => ({ default: m.PriceIntelligencePage })),
);
const ReportsPage = lazy(() =>
  import("../features/reports/ReportsPage").then((m) => ({ default: m.ReportsPage })),
);
const MonitoringPage = lazy(() =>
  import("../features/monitoring/MonitoringPage").then((m) => ({ default: m.MonitoringPage })),
);
const MembersPage = lazy(() =>
  import("../features/members/MembersPage").then((m) => ({ default: m.MembersPage })),
);
const StatusPage = lazy(() =>
  import("../features/status/StatusPage").then((m) => ({ default: m.StatusPage })),
);

export const router = createBrowserRouter([
  { path: "/login", element: <LoginPage /> },
  { path: "/register", element: <RegisterPage /> },
  {
    element: <ProtectedRoute />,
    children: [
      {
        element: <AppShell />,
        children: [
          { index: true, path: "/", element: <OverviewPage /> },
          { path: "catalogue", element: <CataloguePage /> },
          { path: "catalogue/:productId", element: <ProductDetailPage /> },
          { path: "imports", element: <ImportPage /> },
          { path: "sources", element: <SourcesPage /> },
          { path: "competitors", element: <CompetitorsPage /> },
          { path: "notifications", element: <NotificationsPage /> },
          { path: "trends", element: <TrendsPage /> },
          { path: "opportunities", element: <OpportunitiesPage /> },
          { path: "analyst", element: <AnalystPage /> },
          { path: "voice", element: <CustomerVoicePage /> },
          { path: "price-intelligence", element: <PriceIntelligencePage /> },
          { path: "reports", element: <ReportsPage /> },
          { path: "monitoring", element: <MonitoringPage /> },
          { path: "members", element: <MembersPage /> },
          { path: "status", element: <StatusPage /> },
        ],
      },
    ],
  },
  { path: "*", element: <Navigate to="/" replace /> },
]);

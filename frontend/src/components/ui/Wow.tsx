/**
 * The v8 "wow" kit: 3D pointer-tracked tilt, animated count-ups, an aurora
 * backdrop and themed chart shells — all on the existing navy/gold system.
 * Every effect respects prefers-reduced-motion (the CSS media query freezes
 * animations; the tilt hook checks it before attaching) and none of it is
 * decorative-only: the same components carry REAL API data end to end.
 */

import {
  motion,
  motion as motion2,
  useMotionValue,
  useSpring,
  useTransform,
} from "framer-motion";
import {
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  PolarAngleAxis,
  RadialBar,
  RadialBarChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

/* --- reduced motion ------------------------------------------------------- */
function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

/* --- 3D tilt -------------------------------------------------------------- */
/**
 * Pointer-tracked 3D tilt (max ~7deg). Springs keep the return-to-rest motion
 * smooth; on touch devices and reduced-motion the tilt simply never engages.
 */
export function TiltCard({
  children,
  className,
  maxTilt = 7,
  style,
}: {
  children: ReactNode;
  className?: string;
  maxTilt?: number;
  style?: CSSProperties;
}) {
  const ref = useRef<HTMLDivElement | null>(null);
  const px = useMotionValue(0);
  const py = useMotionValue(0);
  const springX = useSpring(px, { stiffness: 220, damping: 18 });
  const springY = useSpring(py, { stiffness: 220, damping: 18 });
  const rotateX = useTransform(springY, [-0.5, 0.5], [maxTilt, -maxTilt]);
  const rotateY = useTransform(springX, [-0.5, 0.5], [-maxTilt, maxTilt]);
  // Decided once at mount: no effect, no cascading setState (lint-clean).
  const [enabled] = useState(() => !prefersReducedMotion());

  return (
    <div
      ref={ref}
      className={className}
      style={style}
      onPointerMove={
        enabled
          ? (event) => {
              // Guarded INSIDE the handler: refs are never read during render.
              const rect = ref.current?.getBoundingClientRect();
              if (!rect) return;
              px.set((event.clientX - rect.left) / rect.width - 0.5);
              py.set((event.clientY - rect.top) / rect.height - 0.5);
            }
          : undefined
      }
      onPointerLeave={
        enabled
          ? () => {
              px.set(0);
              py.set(0);
            }
          : undefined
      }
    >
      <motion.div
        // v10 hit-test fix (found in the live browser walk): the old wrapper
        // carried `perspective(900px)` + `transform-style: preserve-3d`, which
        // placed every child plane infinitesimally BEHIND the wrapper —
        // Chromium then hit-tested the wrapper first and the button inside
        // (e.g. "Sign in") was UNCLICKABLE in real browsers (jsdom never
        // hits this). framer-motion's `transformPerspective` bakes the
        // perspective into the SAME element that contains the children, so
        // the 3D look stays and hit testing is flat and correct.
        style={{ rotateX, rotateY, transformPerspective: 900 }}
        className="h-full w-full"
      >
        {children}
      </motion.div>
    </div>
  );
}


/* --- count-up ------------------------------------------------------------- */
/** Animated number that counts from 0 to `value` on first appearance. */
export function CountUp({
  value,
  duration = 900,
  format,
}: {
  value: number;
  duration?: number;
  format?: (n: number) => string;
}) {
  const [reduced] = useState(() => prefersReducedMotion());
  const [display, setDisplay] = useState(() => (reduced ? value : 0));

  useEffect(() => {
    if (reduced) return;
    // All setState happens INSIDE the rAF callback (never synchronously in the
    // effect body), so a value change schedules work instead of cascading.
    let raf = 0;
    const startedAt = performance.now();
    const tick = (now: number): void => {
      const progress = Math.min(1, (now - startedAt) / duration);
      const eased = 1 - Math.pow(1 - progress, 3);
      setDisplay(Math.round(value * eased));
      if (progress < 1) {
        raf = requestAnimationFrame(tick);
      }
    };
    raf = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(raf);
    };
  }, [value, duration, reduced]);

  if (reduced) {
    const immediate = format ? format(value) : String(value);
    return <span>{immediate}</span>;
  }
  return <span>{format ? format(display) : String(display)}</span>;
}

/* --- aurora backdrop ------------------------------------------------------- */
/** Slow-drifting gradient orbs behind the auth screens. Pure CSS animation. */
export function AuroraBackground({ children }: { children: ReactNode }) {
  return (
    <div className="relative min-h-dvh overflow-hidden bg-navy-950">
      <div className="mp-aurora pointer-events-none absolute inset-0" aria-hidden="true">
        <span className="mp-orb mp-orb-a" />
        <span className="mp-orb mp-orb-b" />
        <span className="mp-orb mp-orb-c" />
      </div>
      <div className="relative z-10">{children}</div>
    </div>
  );
}

/* --- hero stat ------------------------------------------------------------- */
const TONE_TEXT: Record<string, string> = {
  ok: "text-emerald-300",
  info: "text-sky-300",
  warn: "text-amber-300",
  fail: "text-rose-300",
  gold: "text-gold-300",
  neutral: "text-ink-100",
};

export function WowStat({
  label,
  value,
  tone = "neutral",
  glyph,
  sub,
}: {
  label: string;
  value: number | string;
  tone?: string;
  glyph?: string;
  sub?: string;
}) {
  return (
    <TiltCard className="h-full">
      <div className="h-full rounded-card border border-navy-700 bg-navy-900/70 p-4 shadow-glow backdrop-blur-sm">
        <div className="flex items-center gap-2">
          {glyph ? <span aria-hidden="true">{glyph}</span> : null}
          <p className="text-xs font-medium uppercase tracking-wide text-ink-400">{label}</p>
        </div>
        <p className={`mt-2 text-3xl font-bold ${TONE_TEXT[tone] ?? "text-ink-100"}`}>
          {typeof value === "number" ? <CountUp value={value} /> : value}
        </p>
        {sub ? <p className="mt-1 text-xs text-ink-400">{sub}</p> : null}
      </div>
    </TiltCard>
  );
}

/* --- chart shell ------------------------------------------------------------ */
const AXIS = "#9aa4b5";
const GRID = "#1b2740";
const GOLD = "#d9b545";
const SKY = "#5ea1d8";
const EMERALD = "#34d399";

export const chartColors = { gold: GOLD, sky: SKY, emerald: EMERALD, axis: AXIS, grid: GRID };

/** Themed wrapper: Card look + ResponsiveContainer + the shared tooltip style. */
export function ChartCard({
  title,
  subtitle,
  height = 260,
  children,
}: {
  title: string;
  subtitle?: string;
  height?: number;
  /** A recharts chart element (AreaChart/BarChart/LineChart/...). */
  children: ReactNode;
}) {
  const reduceMotion = prefersReducedMotion();
  return (
    <motion.section
      initial={reduceMotion ? false : { opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: reduceMotion ? 0 : 0.35, ease: "easeOut" }}
      className="rounded-card border border-navy-700 bg-navy-900/70 p-4 shadow-glow backdrop-blur-sm"
    >
      <h2 className="text-sm font-semibold text-ink-100">{title}</h2>
      {subtitle ? <p className="mt-0.5 text-xs text-ink-400">{subtitle}</p> : null}
      <div style={{ height }} className="mt-3">
        <ResponsiveContainer width="100%" height="100%">
          {children as React.ReactElement}
        </ResponsiveContainer>
      </div>
    </motion.section>
  );
}

/** Shared tooltip: dark glass, gold title. */
export function ChartTooltip({
  active,
  payload,
  label,
  formatter,
}: {
  active?: boolean;
  payload?: Array<{ name?: string; value?: number | string; color?: string }>;
  label?: string | number;
  formatter?: (value: number | string, name?: string) => string;
}) {
  if (active !== true || !payload || payload.length === 0) return null;
  return (
    <div className="rounded-md border border-navy-600 bg-navy-900/95 px-3 py-2 text-xs text-ink-100 shadow-lg">
      {label !== undefined ? <p className="mb-1 font-medium text-gold-300">{String(label)}</p> : null}
      {payload.map((entry, index) => (
        <p key={index} style={{ color: entry.color }}>
          {entry.name}: {formatter ? formatter(entry.value ?? "", entry.name) : String(entry.value ?? "")}
        </p>
      ))}
    </div>
  );
}

/* --- convenience charts (used by pages; all fed by REAL API rows) ------------ */
export function UsageBarChart({
  data,
}: {
  data: Array<{ name: string; count: number }>;
}) {
  return (
    <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -16 }}>
      <CartesianGrid stroke={GRID} strokeDasharray="3 3" vertical={false} />
      <XAxis dataKey="name" tick={{ fill: AXIS, fontSize: 11 }} stroke={GRID} />
      <YAxis tick={{ fill: AXIS, fontSize: 11 }} stroke={GRID} allowDecimals={false} />
      <Tooltip content={<ChartTooltip />} cursor={{ fill: "#131d31" }} />
      <Bar dataKey="count" fill={GOLD} radius={[6, 6, 0, 0]} maxBarSize={44} />
    </BarChart>
  );
}



/** Compact distribution chart for real category/status/theme counts. */
export function DistributionBarChart({
  data,
  valueLabel = "records",
}: {
  data: Array<{ label: string; value: number }>;
  valueLabel?: string;
}) {
  return (
    <BarChart data={data} margin={{ top: 8, right: 12, bottom: 4, left: 0 }}>
      <CartesianGrid stroke={GRID} strokeDasharray="3 3" vertical={false} />
      <XAxis dataKey="label" tick={{ fill: AXIS, fontSize: 10 }} stroke={GRID} interval={0} />
      <YAxis tick={{ fill: AXIS, fontSize: 11 }} stroke={GRID} allowDecimals={false} width={32} />
      <Tooltip content={<ChartTooltip formatter={(value) => `${String(value)} ${valueLabel}`} />} cursor={{ fill: "#131d31" }} />
      <Bar dataKey="value" name={valueLabel} fill={SKY} radius={[5, 5, 0, 0]} maxBarSize={40} />
    </BarChart>
  );
}

export function TrendAreaChart({
  data,
}: {
  data: Array<{ label: string; value: number }>;
}) {
  return (
    <AreaChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -16 }}>
      <defs>
        <linearGradient id="mpTrendFill" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={GOLD} stopOpacity={0.45} />
          <stop offset="100%" stopColor={GOLD} stopOpacity={0.04} />
        </linearGradient>
      </defs>
      <CartesianGrid stroke={GRID} strokeDasharray="3 3" vertical={false} />
      <XAxis dataKey="label" tick={{ fill: AXIS, fontSize: 11 }} stroke={GRID} />
      <YAxis domain={["auto", "auto"]} tick={{ fill: AXIS, fontSize: 11 }} stroke={GRID} />
      <Tooltip content={<ChartTooltip />} />
      <Area
        type="monotone"
        dataKey="value"
        name="observed signal"
        stroke={GOLD}
        strokeWidth={2}
        fill="url(#mpTrendFill)"
      />
    </AreaChart>
  );
}

export function PriceHistoryLineChart({
  data,
}: {
  data: Array<{ label: string; customer: number | null; competitor: number | null }>;
}) {
  return (
    <LineChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -8 }}>
      <CartesianGrid stroke={GRID} strokeDasharray="3 3" vertical={false} />
      <XAxis dataKey="label" tick={{ fill: AXIS, fontSize: 11 }} stroke={GRID} />
      <YAxis tick={{ fill: AXIS, fontSize: 11 }} stroke={GRID} domain={["auto", "auto"]} />
      <Tooltip content={<ChartTooltip />} />
      <Line
        type="monotone"
        dataKey="customer"
        name="Our price"
        stroke={GOLD}
        strokeWidth={2}
        dot={{ r: 3, fill: GOLD }}
        connectNulls
      />
      <Line
        type="monotone"
        dataKey="competitor"
        name="Competitor"
        stroke={SKY}
        strokeWidth={2}
        dot={{ r: 3, fill: SKY }}
        connectNulls
      />
    </LineChart>
  );
}

/* ==========================================================================
   v10 additions — PageHero, SectionReveal, StatCard, RadialGauge, Sparkline,
   DataConstellation. Same rules as the v8 kit: real data in, reduced motion
   respected, no new dependencies.
   ========================================================================== */

/** Every page opens with the same hero: kicker, gradient title, actions. */
export function PageHero({
  kicker,
  title,
  subtitle,
  actions,
  canvas = false,
}: {
  kicker: string;
  title: string;
  subtitle?: string;
  actions?: ReactNode;
  /** Draw the slow data-constellation backdrop (Overview only). */
  canvas?: boolean;
}) {
  const reduceMotion = prefersReducedMotion();
  return (
    <motion.header
      initial={reduceMotion ? false : { opacity: 0, y: 16 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: reduceMotion ? 0 : 0.5, ease: [0.22, 1, 0.36, 1] }}
      className="mp-hero mb-7 px-6 py-6 md:px-8 md:py-7"
    >
      {canvas ? <DataConstellation /> : null}
      <div className="mp-hero-body flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <p className="mp-hero-kicker">{kicker}</p>
          <h1 className="mp-hero-title mt-2.5">{title}</h1>
          <div className="mp-hero-underline" aria-hidden="true" />
          {subtitle !== undefined && (
            <p className="mt-3 max-w-2xl text-[13px] leading-relaxed text-ink-400">{subtitle}</p>
          )}
        </div>
        {actions !== undefined && <div className="flex shrink-0 flex-wrap items-center gap-2.5">{actions}</div>}
      </div>
    </motion.header>
  );
}

/** Scroll-into-view reveal for sections; a wrapper, never a data owner. */
export function SectionReveal({
  children,
  className,
  delay = 0,
}: {
  children: ReactNode;
  className?: string;
  delay?: number;
}) {
  const reduceMotion = prefersReducedMotion();
  return (
    <motion2.section
      initial={reduceMotion ? false : { opacity: 0, y: 18 }}
      whileInView={{ opacity: 1, y: 0 }}
      viewport={{ once: true, margin: "-60px" }}
      transition={{ duration: reduceMotion ? 0 : 0.5, delay: reduceMotion ? 0 : delay, ease: [0.22, 1, 0.36, 1] }}
      className={"mp-reveal " + (className ?? "")}
    >
      {children}
    </motion2.section>
  );
}

const STAT_TONES: Record<string, string> = {
  ok: "text-emerald-300",
  info: "text-sky-300",
  warn: "text-amber-300",
  fail: "text-rose-300",
  gold: "text-gold-300",
  neutral: "text-ink-50",
};

/**
 * The v10 KPI card: icon + label, animated count-up, optional sub line and a
 * REAL sparkline of the metric's history (when the API provides one).
 */
export function StatCard({
  label,
  value,
  icon,
  tone = "neutral",
  sub,
  spark,
  sparkDataKey = "value",
  format,
}: {
  label: string;
  value: number | string;
  icon?: ReactNode;
  tone?: string;
  sub?: string;
  spark?: Array<Record<string, unknown>>;
  sparkDataKey?: string;
  format?: (n: number) => string;
}) {
  const reduceMotion = prefersReducedMotion();
  return (
    <motion.div
      initial={reduceMotion ? false : { opacity: 0, y: 14 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: reduceMotion ? 0 : 0.45, ease: [0.22, 1, 0.36, 1] }}
      className="mp-stat mp-lift h-full"
    >
      <div className="flex items-center justify-between gap-2">
        <p className="text-[10px] font-bold uppercase tracking-[0.14em] text-ink-400">{label}</p>
        {icon ? <span className="text-gold-300/90" aria-hidden="true">{icon}</span> : null}
      </div>
      <p className={`mp-stat-value mt-2 text-[30px] font-bold leading-none ${STAT_TONES[tone] ?? "text-ink-50"}`}>
        {typeof value === "number" ? <CountUp value={value} {...(format !== undefined ? { format } : {})} /> : value}
      </p>
      {sub !== undefined && <p className="mt-1.5 text-[11px] text-ink-400">{sub}</p>}
      {spark !== undefined && spark.length >= 2 ? (
        <div className="mp-stat-spark" aria-hidden="true">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={spark} margin={{ top: 2, right: 0, bottom: 0, left: 0 }}>
              <defs>
                <linearGradient id={`mpSpark-${label.replace(/\W+/g, "")}`} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={GOLD} stopOpacity={0.5} />
                  <stop offset="100%" stopColor={GOLD} stopOpacity={0} />
                </linearGradient>
              </defs>
              <Area
                type="monotone"
                dataKey={sparkDataKey}
                stroke={GOLD}
                strokeWidth={1.6}
                fill={`url(#mpSpark-${label.replace(/\W+/g, "")})`}
                isAnimationActive={!reduceMotion}
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      ) : null}
    </motion.div>
  );
}

/** Single-value radial gauge (source health, confidence, coverage). */
export function RadialGauge({
  value,
  label,
  tone = GOLD,
}: {
  /** 0-100 */
  value: number;
  label: string;
  tone?: string;
}) {
  const reduceMotion = prefersReducedMotion();
  const data = [{ name: label, value: Math.max(0, Math.min(100, value)) }];
  return (
    <div className="relative h-full min-h-[150px]">
      <ResponsiveContainer width="100%" height="100%">
        <RadialBarChart
          data={data}
          innerRadius="72%"
          outerRadius="100%"
          startAngle={220}
          endAngle={-40}
          barSize={12}
        >
          <PolarAngleAxis type="number" domain={[0, 100]} tick={false} axisLine={false} />
          <RadialBar
            background={{ fill: "#1b2740" }}
            dataKey="value"
            cornerRadius={6}
            fill={tone}
            isAnimationActive={!reduceMotion}
          />
        </RadialBarChart>
      </ResponsiveContainer>
      <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
        <p className="mp-stat-value text-2xl font-bold text-ink-50">
          <CountUp value={Math.round(value)} format={(n: number) => `${String(n)}%`} />
        </p>
        <p className="mt-0.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-ink-400">{label}</p>
      </div>
    </div>
  );
}

/**
 * Slow "data constellation" canvas: drifting nodes linked by fading lines —
 * the market as a network. Decorative ONLY (aria-hidden), pauses under
 * prefers-reduced-motion, never touches React state per frame.
 */
export function DataConstellation({ density = 46 }: { density?: number }) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (canvas === null) return;
    if (prefersReducedMotion()) return;
    const context = canvas.getContext("2d");
    if (context === null) return;
    const ctx = context;
    const cv = canvas;

    let raf = 0;
    let width = 0;
    let height = 0;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    type Node = { x: number; y: number; vx: number; vy: number; r: number };
    let nodes: Node[] = [];

    function resize() {
      const rect = cv.getBoundingClientRect();
      width = rect.width;
      height = rect.height;
      cv.width = Math.max(1, Math.round(width * dpr));
      cv.height = Math.max(1, Math.round(height * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const count = Math.max(18, Math.round((width * height) / 26000) + density / 2);
      nodes = Array.from({ length: count }, () => ({
        x: Math.random() * width,
        y: Math.random() * height,
        vx: (Math.random() - 0.5) * 0.22,
        vy: (Math.random() - 0.5) * 0.22,
        r: Math.random() * 1.6 + 0.7,
      }));
    }
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(cv);

    const GOLD = "210, 177, 91";
    const SKY = "94, 161, 216";
    function frame() {
      ctx.clearRect(0, 0, width, height);
      for (const node of nodes) {
        node.x += node.vx;
        node.y += node.vy;
        if (node.x < -8) node.x = width + 8;
        if (node.x > width + 8) node.x = -8;
        if (node.y < -8) node.y = height + 8;
        if (node.y > height + 8) node.y = -8;
      }
      for (let i = 0; i < nodes.length; i++) {
        const a = nodes[i];
        if (a === undefined) continue;
        for (let j = i + 1; j < nodes.length; j++) {
          const b = nodes[j];
          if (b === undefined) continue;
          const dx = a.x - b.x;
          const dy = a.y - b.y;
          const dist2 = dx * dx + dy * dy;
          if (dist2 < 110 * 110) {
            const alpha = (1 - Math.sqrt(dist2) / 110) * 0.16;
            ctx.strokeStyle = `rgba(${j % 3 === 0 ? SKY : GOLD}, ${alpha.toFixed(3)})`;
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(b.x, b.y);
            ctx.stroke();
          }
        }
      }
      for (const node of nodes) {
        ctx.fillStyle = `rgba(${GOLD}, 0.55)`;
        ctx.beginPath();
        ctx.arc(node.x, node.y, node.r, 0, Math.PI * 2);
        ctx.fill();
      }
      raf = requestAnimationFrame(frame);
    }
    raf = requestAnimationFrame(frame);
    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
    };
  }, [density]);

  return (
    <canvas
      ref={canvasRef}
      className="mp-hero-canvas"
      aria-hidden="true"
      style={{ pointerEvents: "none" }}
    />
  );
}

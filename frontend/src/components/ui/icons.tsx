/**
 * Inline SVG icon set (v10 design system) — zero dependencies, currentColor,
 * 1.6px stroke, 17px default box. Icons are decorative: every consumer pairs
 * them with visible text (or an aria-label), so they are aria-hidden.
 */

import type { CSSProperties } from "react";

type IconProps = { size?: number; className?: string; style?: CSSProperties };

function Base({ size = 17, className, style, children }: IconProps & { children: React.ReactNode }) {
  return (
    <svg
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={"mp-nav-icon " + (className ?? "")}
      style={style}
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

export const IconPulse = (p: IconProps) => (
  <Base {...p}><path d="M3 12h4l2.5-7 4 14 2.5-7H21" /></Base>
);
export const IconBox = (p: IconProps) => (
  <Base {...p}><path d="M21 8.2 12 3 3 8.2v7.6L12 21l9-5.2V8.2Z" /><path d="M3 8.2 12 13l9-4.8M12 13v8" /></Base>
);
export const IconUpload = (p: IconProps) => (
  <Base {...p}><path d="M12 15V4m0 0 4 4m-4-4L8 8" /><path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3" /></Base>
);
export const IconScale = (p: IconProps) => (
  <Base {...p}><path d="M12 4v16M7 7h10" /><path d="M7 7 3.5 14a3.5 3.5 0 0 0 7 0L7 7ZM17 7l-3.5 7a3.5 3.5 0 0 0 7 0L17 7Z" /></Base>
);
export const IconTrending = (p: IconProps) => (
  <Base {...p}><path d="M3 17l6-6 4 4 8-8" /><path d="M15 7h6v6" /></Base>
);
export const IconVoice = (p: IconProps) => (
  <Base {...p}><rect x="4" y="8" width="16" height="11" rx="3" /><path d="M12 8V4m0 0-3 3m3-3 3 3" /><circle cx="9" cy="13.5" r="1" fill="currentColor" stroke="none" /><circle cx="15" cy="13.5" r="1" fill="currentColor" stroke="none" /></Base>
);
export const IconTarget = (p: IconProps) => (
  <Base {...p}><circle cx="12" cy="12" r="8.5" /><circle cx="12" cy="12" r="4.5" /><circle cx="12" cy="12" r="1" fill="currentColor" stroke="none" /></Base>
);
export const IconSparkles = (p: IconProps) => (
  <Base {...p}><path d="M12 3l1.7 4.6L18 9.3l-4.3 1.7L12 15.6l-1.7-4.6L6 9.3l4.3-1.7L12 3Z" /><path d="M19 14l.8 2.2L22 17l-2.2.8L19 20l-.8-2.2L16 17l2.2-.8L19 14ZM5.5 15.5l.6 1.7 1.7.6-1.7.6-.6 1.7-.6-1.7L3.2 18l1.7-.6.6-1.9Z" /></Base>
);
export const IconBell = (p: IconProps) => (
  <Base {...p}><path d="M18 9a6 6 0 1 0-12 0c0 5-2 6-2 6h16s-2-1-2-6" /><path d="M10.3 19a2 2 0 0 0 3.4 0" /></Base>
);
export const IconFile = (p: IconProps) => (
  <Base {...p}><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5Z" /><path d="M14 3v5h5M9 13h6M9 17h4" /></Base>
);
export const IconPlug = (p: IconProps) => (
  <Base {...p}><path d="M9 3v5m6-5v5" /><path d="M6 8h12v3a6 6 0 0 1-12 0V8Z" /><path d="M12 17v4" /></Base>
);
export const IconActivity = (p: IconProps) => (
  <Base {...p}><rect x="3" y="4" width="18" height="14" rx="2.5" /><path d="M7 12.5l3-3 2.5 2.5L17 8" /><path d="M9 21h6" /></Base>
);
export const IconShield = (p: IconProps) => (
  <Base {...p}><path d="M12 3l7.5 3v5.5c0 4.6-3.2 7.6-7.5 9.5-4.3-1.9-7.5-4.9-7.5-9.5V6L12 3Z" /><path d="M9.2 12l2 2 3.6-3.8" /></Base>
);
export const IconUsers = (p: IconProps) => (
  <Base {...p}><circle cx="9" cy="8" r="3.4" /><path d="M3.5 20c.6-3.3 2.9-5 5.5-5s4.9 1.7 5.5 5" /><path d="M15.5 5.6a3.4 3.4 0 0 1 0 4.8M17.8 15.2c1.6.7 2.5 2.2 2.8 4.3" /></Base>
);
export const IconGlobe = (p: IconProps) => (
  <Base {...p}><circle cx="12" cy="12" r="8.5" /><path d="M3.5 12h17M12 3.5c2.6 2.4 4 5.2 4 8.5s-1.4 6.1-4 8.5c-2.6-2.4-4-5.2-4-8.5s1.4-6.1 4-8.5Z" /></Base>
);
export const IconDatabase = (p: IconProps) => (
  <Base {...p}><ellipse cx="12" cy="5.5" rx="7.5" ry="2.8" /><path d="M4.5 5.5v13c0 1.6 3.4 2.8 7.5 2.8s7.5-1.2 7.5-2.8v-13" /><path d="M4.5 12c0 1.6 3.4 2.8 7.5 2.8s7.5-1.2 7.5-2.8" /></Base>
);
export const IconArrowRight = (p: IconProps) => (
  <Base {...p}><path d="M4 12h15m0 0-5.5-5.5M19 12l-5.5 5.5" /></Base>
);
export const IconRefresh = (p: IconProps) => (
  <Base {...p}><path d="M20 11a8 8 0 0 0-14.9-3M4 13a8 8 0 0 0 14.9 3" /><path d="M20 4v4h-4M4 20v-4h4" /></Base>
);
export const IconCheck = (p: IconProps) => (
  <Base {...p}><circle cx="12" cy="12" r="8.5" /><path d="M8.4 12.2l2.4 2.4 4.8-5" /></Base>
);
export const IconAlert = (p: IconProps) => (
  <Base {...p}><path d="M12 4 2.8 19.5h18.4L12 4Z" /><path d="M12 10.2v4M12 16.9v.1" /></Base>
);
export const IconSearch = (p: IconProps) => (
  <Base {...p}><circle cx="11" cy="11" r="6.5" /><path d="M20 20l-4.4-4.4" /></Base>
);
export const IconClock = (p: IconProps) => (
  <Base {...p}><circle cx="12" cy="12" r="8.5" /><path d="M12 7.5V12l3 2" /></Base>
);
export const IconChat = (p: IconProps) => (
  <Base {...p}><path d="M21 11.5a7.5 7.5 0 0 1-11 6.6L4 19.5l1.4-5A7.5 7.5 0 1 1 21 11.5Z" /></Base>
);
export const IconReport = (p: IconProps) => (
  <Base {...p}><rect x="4" y="4" width="16" height="16" rx="2.5" /><path d="M8 15v-3.5M12 15V8.5M16 15v-5" /></Base>
);

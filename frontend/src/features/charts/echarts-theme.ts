import type { ResolvedTheme } from "@/components/theme-provider";
import type { ChartThemeColors } from "./telemetry-chart";

const FALLBACK_COLORS: Record<ResolvedTheme, ChartThemeColors> = {
  light: {
    foreground: "#26303B",
    mutedForeground: "hsl(60, 3%, 39%)",
    border: "hsl(60, 4%, 85%)",
    popover: "#FFFFFF",
    popoverForeground: "#26303B",
    muted: "hsl(60, 5%, 91.5%)",
    primary: "#226E61",
  },
  dark: {
    foreground: "#E0E6EB",
    mutedForeground: "hsl(210, 10%, 62%)",
    border: "hsl(213, 12%, 25%)",
    popover: "hsl(213, 16%, 13%)",
    popoverForeground: "#E0E6EB",
    muted: "hsl(213, 14%, 16%)",
    primary: "#89BDAF",
  },
};

/** Detector inputs: distinct from the reading colours, readable on either background. */
const SERIES_PALETTES: Record<ResolvedTheme, readonly string[]> = {
  light: ["#2f6db3", "#c0562e", "#7a4fb0", "#2e8a57", "#a0711a", "#a43f74", "#3f8590", "#6b6b6b"],
  dark: ["#7fb0ea", "#f09a74", "#c0a2ef", "#7fcf9f", "#e2bb63", "#ec95c2", "#86c9d3", "#b5b5b5"],
};

const TOKEN_NAMES = {
  foreground: "--foreground",
  mutedForeground: "--muted-foreground",
  border: "--border",
  popover: "--popover",
  popoverForeground: "--popover-foreground",
  muted: "--muted",
  primary: "--primary",
} as const;

export const resolveChartThemeColors = (
  resolvedTheme: ResolvedTheme,
  root: Element = document.documentElement,
): ChartThemeColors => {
  const styles = getComputedStyle(root);
  const fallback = FALLBACK_COLORS[resolvedTheme];
  const resolveColor = (key: keyof typeof TOKEN_NAMES): string => {
    const value = styles.getPropertyValue(TOKEN_NAMES[key]).trim();
    if (!value) return fallback[key];
    // The canvas accepts modern CSS colors, but ZRender's hover/gradient color
    // parser requires comma-separated channels. Use that syntax everywhere.
    if (value.includes(",")) return `hsl(${value})`;
    const [channels = "", alpha] = value.split("/");
    const components = channels.trim().split(/\s+/).join(", ");
    return alpha === undefined
      ? `hsl(${components})`
      : `hsla(${components}, ${alpha.trim()})`;
  };
  return {
    foreground: resolveColor("foreground"),
    mutedForeground: resolveColor("mutedForeground"),
    border: resolveColor("border"),
    popover: resolveColor("popover"),
    popoverForeground: resolveColor("popoverForeground"),
    muted: resolveColor("muted"),
    primary: resolveColor("primary"),
    seriesPalette: SERIES_PALETTES[resolvedTheme],
    alarmBoundary: resolvedTheme === "dark" ? "#f87171" : "#b91c1c",
    alarmFill: resolvedTheme === "dark"
      ? "rgba(248, 113, 113, 0.11)"
      : "rgba(185, 28, 28, 0.075)",
    outsideInterval: resolvedTheme === "dark" ? "#fbbf24" : "#b45309",
  };
};

/** Canvas text cannot read CSS variables; keep in step with --font-sans in App.css. */
export const CHART_FONT = '"Geist Variable", "Helvetica Neue", Helvetica, Arial, sans-serif';

export const createEChartsTheme = (colors: ChartThemeColors) => ({
  backgroundColor: "transparent",
  textStyle: { color: colors.foreground, fontFamily: CHART_FONT },
  legend: { textStyle: { color: colors.foreground } },
  timeAxis: {
    axisLine: { lineStyle: { color: colors.border } },
    axisLabel: { color: colors.mutedForeground },
    splitLine: { lineStyle: { color: colors.border } },
  },
  valueAxis: {
    axisLine: { lineStyle: { color: colors.border } },
    axisLabel: { color: colors.mutedForeground },
    splitLine: { lineStyle: { color: colors.border } },
  },
  logAxis: {
    axisLine: { lineStyle: { color: colors.border } },
    axisLabel: { color: colors.mutedForeground },
    splitLine: { lineStyle: { color: colors.border } },
  },
  tooltip: {
    backgroundColor: colors.popover,
    borderColor: colors.border,
    textStyle: { color: colors.popoverForeground },
  },
  dataZoom: {
    borderColor: colors.border,
    backgroundColor: colors.muted,
  },
});
